"""The lab's fine-tuned micro-SAM models, kept in one shared folder (for example on CRSP).

The folder is named by `--models` or the environment variable RBPMS_MODELS and holds:

    models.csv           one row per released version: date, base model, file checksum, what it learned from
    promotions.csv       when each version became the one to use, by whom and why (its score)
    CURRENT              the name of the version to use now
    rgc-v1/model.pt      the weights (only what micro-SAM needs: about half the size of the training file)
    rgc-v1/MODEL.md      how it was trained, and its score on the retina it never saw

Anywhere a checkpoint is asked for (`microsam_batch.py --checkpoint`, `review_napari.py --checkpoint`,
the notebook's CHECKPOINT, HPC3's CHECKPOINT=), a version name (`rgc-v1`) or `current` works as well as a
path. A run stores the version name, not `current`, so a later promotion never mixes models in one run.
Versions are never overwritten: train again under a new name.

    python scripts/models.py list
    python scripts/models.py release <training>/checkpoints/<name> --version rgc-v2 --note "rounds 1-3"
    python scripts/models.py promote rgc-v2 --by <initials> --why "<held-out>: precision a -> b, recall c -> d"
    python scripts/models.py which current

Only the standard library is needed, except for `release` (PyTorch).
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path

ENV = "RBPMS_MODELS"
MODEL_FILE = "model.pt"
COLUMNS = ["version", "released_at", "base_model", "file", "sha256", "mb", "trained_from", "crops",
           "held_out", "training_name", "note"]
PROMOTION_COLUMNS = ["version", "promoted_at", "by", "why"]
NAME = re.compile(r"^[A-Za-z][A-Za-z0-9._-]{0,63}$")


def models_dir(models=None) -> Path | None:
    p = models or os.environ.get(ENV)
    return Path(p).expanduser() if p else None


def _rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _append(path: Path, columns, row: dict) -> None:
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerow(row)


def versions(models=None) -> list[dict]:
    d = models_dir(models)
    return _rows(d / "models.csv") if d else []


def current(models=None) -> str | None:
    d = models_dir(models)
    p = d / "CURRENT" if d else None
    return p.read_text(encoding="utf-8").strip() or None if p and p.exists() else None


def sha256(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def is_version_name(value) -> bool:
    """A version name rather than a file: no folder separator and not an existing file."""
    if not value:
        return False
    v = str(value)
    return "/" not in v and "\\" not in v and not v.endswith(".pt") and not Path(v).expanduser().exists()


def pin(value, models=None) -> str | None:
    """`current` -> the version it names now; anything else unchanged. Runs store the pinned name."""
    if value != "current":
        return value
    v = current(models)
    if not v:
        d = models_dir(models)
        raise FileNotFoundError(f"no current model: {d / 'CURRENT' if d else f'set {ENV} to the models folder'}")
    return v


def resolve(value, models=None) -> str | None:
    """A checkpoint path, a version name or `current` -> the file to load (None stays None)."""
    if not value:
        return None
    if not is_version_name(value):
        return str(Path(value).expanduser())
    name = pin(value, models)
    d = models_dir(models)
    if d is None:
        raise FileNotFoundError(f"model {name!r}: set {ENV} to the shared models folder, or give a file path")
    p = d / name / MODEL_FILE
    if not p.exists():
        known = ", ".join(r["version"] for r in versions(models)) or "none"
        raise FileNotFoundError(f"model {name!r} is not in {d} (released: {known})")
    return str(p)


def describe(value, models=None) -> dict:
    """What a run should record about its checkpoint: the version, the file and its checksum."""
    if not value:
        return {}
    path = resolve(value, models)
    name = pin(value, models) if is_version_name(value) else None
    row = next((r for r in versions(models) if r["version"] == name), {}) if name else {}
    digest = sha256(path)
    if row.get("sha256") and row["sha256"] != digest:
        raise ValueError(f"{path} does not match its checksum in models.csv: the file was changed or damaged")
    return dict(checkpoint_version=name or "", checkpoint_file=path, checkpoint_sha256=digest)


# ---------------------------------------------------------------- release and promote
def _checkpoint_file(src: Path) -> Path:
    src = Path(src).expanduser()
    return src / "best.pt" if src.is_dir() else src


def release(src, version: str, models=None, note: str = "", base_model: str = "", by: str = "") -> dict:
    """Copy a trained checkpoint into the models folder as `version`: only the weights micro-SAM needs
    (the model and its decoder; no optimizer), its training card, and a row in models.csv."""
    import torch
    if not NAME.match(version) or version == "current":
        raise ValueError(f"version {version!r}: letters, digits, '.', '_' or '-', starting with a letter")
    d = models_dir(models)
    if d is None:
        raise ValueError(f"give --models or set {ENV}")
    out = d / version
    if out.exists() or any(r["version"] == version for r in versions(d)):
        raise FileExistsError(f"{out} exists: versions are never replaced, choose a new name")
    ck = _checkpoint_file(src)
    state = torch.load(ck, map_location="cpu", weights_only=False)
    keep = {k: state[k] for k in ("model_state", "decoder_state") if k in state}
    if "model_state" not in keep:
        raise ValueError(f"{ck} has no model_state: is it a micro-SAM training checkpoint?")
    out.mkdir(parents=True)
    torch.save(keep, out / MODEL_FILE)
    digest, mb = sha256(out / MODEL_FILE), round((out / MODEL_FILE).stat().st_size / 1e6, 1)

    card = ck.parent / "MODEL.md"                        # written by finetune.py train
    # what it learned from: training.json beside the checkpoint (written when it was trained), else the
    # training folder's export.json, which a later export may have changed
    exp = next((p for p in (ck.parent / "training.json", ck.parent.parent.parent / "export.json") if p.exists()), None)
    info = json.loads(exp.read_text(encoding="utf-8")) if exp else {}
    base = base_model or info.get("start_model") or _from_card(card, "start_model") or ""
    row = dict(version=version, released_at=datetime.now().strftime("%Y-%m-%d %H:%M"), base_model=base,
               file=f"{version}/{MODEL_FILE}", sha256=digest, mb=mb,
               trained_from=";".join(info.get("trained_on", [])), crops=info.get("train_crops", ""),
               held_out=";".join(info.get("hold_out", [])),
               training_name=ck.parent.name, note=note)
    lines = [f"# {version}", "", f"Released {row['released_at']}" + (f" by {by}" if by else "") + ".", "",
             "| | |", "|---|---|", *(f"| {k} | {row[k]} |" for k in COLUMNS[2:] if row[k] != ""), "",
             "Use it with `--checkpoint " + version + "` (and the folder in `" + ENV + "`), or this file's path.", ""]
    if card.exists():
        lines += ["## Training", "", card.read_text(encoding="utf-8").split("\n", 1)[-1].strip(), ""]
    lines += ["## Score on the held-out retina", "", "(paste `finetune.py score` here before promoting)", ""]
    (out / "MODEL.md").write_text("\n".join(lines), encoding="utf-8")
    if exp:
        shutil.copy2(exp, out / "training.json")
    _append(d / "models.csv", COLUMNS, row)
    return row


def _from_card(card: Path, key: str) -> str | None:
    if not card.exists():
        return None
    for line in card.read_text(encoding="utf-8").splitlines():
        m = re.match(rf"^\|\s*{key}\s*\|\s*`?([^|`]+)`?\s*\|", line.strip())
        if m:
            return m.group(1).strip()
    return None


def promote(version: str, by: str, why: str, models=None) -> None:
    """Make `version` the one `current` points to, with who decided and why (the score)."""
    d = models_dir(models)
    if d is None:
        raise ValueError(f"give --models or set {ENV}")
    if not any(r["version"] == version for r in versions(d)):
        raise ValueError(f"{version} is not released in {d}")
    if not why.strip():
        raise ValueError("say why (the score on the held-out retina)")
    (d / "CURRENT").write_text(version + "\n", encoding="utf-8")
    _append(d / "promotions.csv", PROMOTION_COLUMNS,
            dict(version=version, promoted_at=datetime.now().strftime("%Y-%m-%d %H:%M"), by=by, why=why))


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(description="Shared fine-tuned micro-SAM models.")
    p.add_argument("--models", default=None, help=f"the shared models folder (default: ${ENV})")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="released versions; * = current")
    r = sub.add_parser("release", help="copy a trained model into the shared folder")
    r.add_argument("checkpoint", help="<training>/checkpoints/<name> (or its best.pt)")
    r.add_argument("--version", required=True)
    r.add_argument("--note", default="")
    r.add_argument("--by", default="")
    r.add_argument("--base-model", default="")
    pr = sub.add_parser("promote", help="make a version the current one")
    pr.add_argument("version")
    pr.add_argument("--by", required=True)
    pr.add_argument("--why", required=True, help="its score against the current model on the held-out retina")
    w = sub.add_parser("which", help="the file a name points to, and its checksum")
    w.add_argument("name")
    a = p.parse_args(argv)
    if a.cmd == "list":
        cur = current(a.models)
        rows = versions(a.models)
        if not rows:
            print(f"no models in {models_dir(a.models) or f'(set {ENV})'}")
        for r in rows:
            print(f"{'*' if r['version'] == cur else ' '} {r['version']:<12} {r['released_at']}  {r['base_model']:<14} "
                  f"{r['mb']:>6} MB  held out {r['held_out'] or '-':<8} {r['note']}")
    elif a.cmd == "release":
        row = release(a.checkpoint, a.version, a.models, a.note, a.base_model, a.by)
        print(f"released {row['version']} ({row['mb']} MB) -> {models_dir(a.models) / row['file']}")
        print(f"next: score it on the held-out retina, then: python scripts/models.py promote {row['version']} "
              "--by <initials> --why \"...\"")
    elif a.cmd == "promote":
        promote(a.version, a.by, a.why, a.models)
        print(f"current -> {a.version}")
    else:
        print(json.dumps(describe(a.name, a.models), indent=1))


if __name__ == "__main__":
    main()
