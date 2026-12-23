"""Train a lab version of the micro-SAM model on reviewed tiles, in four steps. No step changes the review.

    python scripts/finetune.py triage <training> <run> [<run> ...]        # list every new outline, flag the odd ones
    python scripts/finetune.py export <training> --hold-out "<retina>"    # 512 px training crops; that retina stays unseen
    python scripts/finetune.py train  <training> --name rgc-1             # GPU (analysis/hpc3/microsam-count/finetune.sbatch)
    python scripts/finetune.py score  <new run> --truth <reviewed run>    # is it better on reviewed tiles?

Why whole fields and not single traces: the part of micro-SAM that finds cells learns from images in which every
cell is outlined. An outline that is left out would teach it that a real cell is background. So one bad outline
drops its 512 px crop, not just itself, and the hand traces of the area check are only used to test."""
from __future__ import annotations

import argparse
import json
import math
import random
import re
import sys
from datetime import datetime
from pathlib import Path

import numpy as np

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import microsam_batch as mb  # noqa: E402
import review as rv  # noqa: E402
import tiling  # noqa: E402

PATCH = 512                                          # the training patch of micro-SAM's own notebook
TRACE_COLUMNS = ["sheet", "run", "code", "cell", "image", "kind", "diameter_um", "solidity", "contrast",
                 "hand_overlap", "suggested", "why", "decision"]


def _key(r: dict) -> tuple:
    return r["run"], r["code"], str(r["cell"])


def _saved(rdir) -> list[dict]:
    done = rv.reviewed_codes(rdir) - set(rv.read_skips(rdir))          # a skipped tile never trains
    return [q for q in rv.read_queue(rdir) if q["code"] in done and (Path(rdir) / "corrected" / f"{q['code']}.tif").exists()]


# ---------------------------------------------------------------- 1. triage
def triage_tile(rdir, code: str, s: "mb.Settings | None" = None) -> list[dict]:
    """One row per outline the reviewer drew, redrew or split in this tile. `suggested` is "use", or "check"
    with the reason when the outline is unlike a single RGC."""
    from skimage.measure import label, regionprops
    s, t = s or mb.Settings(), rv.load_tile(rdir, code)
    lab, um = t["corrected"].astype(np.int32), t["um_per_px"] or (s or mb.Settings()).default_um_per_px
    edited = {tiling._as_int(c["cell"]) for c in rv.final_cells_table(lab, t["tile"], um, t["auto"])
              if c["in_core"] and c["origin"] == "edited"}
    m = mb.measure(lab, t["image"], mb.background_map(t["image"], 3 * math.ceil(s.max_diameter_um / um)))
    ratio = dict(zip(np.asarray(m["ids"]).tolist(), (m["mean"] / np.maximum(m["bg"], 1.0)).tolist()))
    hand = {}
    for r in rv.read_checks(rdir):
        if r["code"] == code and r["status"] == "traced" and str(r["round"]) == "1":
            h, i = rv.outline_mask(r["outline"], lab.shape), rv.object_at(lab, float(r["y"]), float(r["x"]))
            if i:
                hand[i] = float((h & (lab == i)).sum() / (h | (lab == i)).sum())
    rows = []
    for p in regionprops(lab):
        if p.label not in edited:
            continue
        under = t["auto"][p.slice][p.image]
        ids, n = np.unique(under[under > 0], return_counts=True)
        best = max((k / (p.area + (t["auto"] == i).sum() - k) for i, k in zip(ids, n)), default=0)
        d, why = 2 * math.sqrt(p.area / math.pi) * um, []
        if not s.min_diameter_um <= d <= 1.4 * s.max_diameter_um:        # 30 to 42 um are mostly real, large RGCs
            why.append("size")
        if p.solidity < 0.85:
            why.append("ragged")
        if label(p.image, connectivity=2).max() > 1:
            why.append("in pieces")
        if s.min_contrast and ratio[p.label] < s.min_contrast:
            why.append("dim")
        if p.label in hand and hand[p.label] < 0.6:
            why.append("unlike the hand trace")
        rows.append(dict(sheet="", run=str(Path(rdir).resolve().parent), code=code, cell=p.label, image=t["queue"]["image"],
                         kind="redrawn" if best >= rv.MATCH_IOU else "new or split", diameter_um=round(d, 1),
                         solidity=round(float(p.solidity), 3), contrast=round(ratio[p.label], 2),
                         hand_overlap=round(hand[p.label], 2) if p.label in hand else "",
                         suggested="check" if why else "use", why=", ".join(why), decision=""))
    return rows


def triage(training, runs) -> list[dict]:
    """`traces.csv` with all new outlines of the reviewed tiles, and `check_*.png` with pictures of the odd ones.
    Decisions already typed in the `decision` column (use / skip) are kept."""
    out = Path(training).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    old = {_key(r): r["decision"] for r in tiling.read_csv_rows(out / "traces.csv")}
    rows, fields = [], []
    for run in runs:
        rdir = rv.review_dir(run)
        for q in _saved(rdir):
            fields.append(dict(run=str(rdir.resolve().parent), code=q["code"], image=q["image"]))
            rows += triage_tile(rdir, q["code"], mb.Settings(min_contrast=rv._min_contrast(rdir)))
    for r in rows:
        r["decision"] = old.get(_key(r), "")
    rows.sort(key=lambda r: (r["suggested"] != "check", r["run"], r["code"], r["cell"]))
    odd = [r for r in rows if r["suggested"] == "check"]
    for i, r in enumerate(odd):
        r["sheet"] = f"{i // 48 + 1}-{i % 48 + 1}"
    tiling.write_csv_rows(out / "traces.csv", TRACE_COLUMNS, rows)
    tiling.write_csv_rows(out / "fields.csv", ["run", "code", "image"], fields)
    for f in out.glob("check_*.png"):
        f.unlink()
    for k in range(0, len(odd), 48):
        _sheet(odd[k:k + 48], out / f"check_{k // 48 + 1}.png")
    return rows


def _sheet(rows, path, half: int = 40):
    from matplotlib.figure import Figure
    fig = Figure(figsize=(16, 2.15 * math.ceil(len(rows) / 8)))
    tiles = {}
    for i, r in enumerate(rows):
        k = (r["run"], r["code"])
        if k not in tiles:
            tiles = {k: rv.load_tile(rv.review_dir(r["run"]), r["code"])}          # one tile in memory
        t, ax = tiles[k], fig.add_subplot(math.ceil(len(rows) / 8), 8, i + 1)
        ys, xs = np.nonzero(t["corrected"] == int(r["cell"]))
        y, x = max(0, int(ys.mean()) - half), max(0, int(xs.mean()) - half)
        sl = (slice(y, y + 2 * half), slice(x, x + 2 * half))
        ax.imshow(t["image"][sl], cmap="gray")
        ax.contour(t["corrected"][sl] == int(r["cell"]), [0.5], colors="yellow", linewidths=1)
        ax.set_title(f"{r['sheet']}: {r['why']}", fontsize=8)
        ax.axis("off")
    fig.tight_layout()
    fig.savefig(path, dpi=80)


# ---------------------------------------------------------------- 2. export
def _starts(n: int, size: int = PATCH) -> list[int]:
    """Starts of the fewest windows of `size` that cover `n` pixels."""
    k = max(1, math.ceil(n / size))
    return [0] if k == 1 else np.linspace(0, n - size, k).astype(int).tolist()


def training_labels(t: dict) -> np.ndarray:
    """The corrected cells, plus the cells of the next tile that reach over the border: they are real cells
    in the picture, so they must not be background."""
    lab = t["corrected"].astype(np.uint32)
    edge = np.where((lab == 0) & (t["neighbours"] > 0), t["neighbours"] + lab.max(), 0)
    return np.where(lab > 0, lab, edge).astype(np.uint32)


def export(training, hold_out=(), val: float = 0.2, seed: int = 0, min_cells: int = 3) -> dict:
    """Write `train/` and `val/` crops from all reviewed tiles except those of the images in `hold_out` (any part
    of the image name). Outlines marked "check" without a decision count as "skip"."""
    from skimage.measure import label
    out = Path(training).expanduser().resolve()
    fields = tiling.read_csv_rows(out / "fields.csv")
    if not fields:
        raise SystemExit("Nothing to export: run `triage` first.")
    skip = {_key(r) for r in tiling.read_csv_rows(out / "traces.csv")
            if (r["decision"].strip().lower() or {"check": "skip"}.get(r["suggested"], "use")) != "use"}
    held = [f for f in fields if any(h.lower() in f["image"].lower() for h in hold_out)]
    use = [f for f in fields if f not in held]
    for h in hold_out:
        if not any(h.lower() in f["image"].lower() for f in fields):
            print(f"Note: no reviewed tile of '{h}' yet, so the new model cannot be tested on it.")
    crops = []
    for f in use:
        t = rv.load_tile(rv.review_dir(f["run"]), f["code"])
        y0, x0, y1, x1 = t["core"]
        lab, img = training_labels(t)[y0:y1, x0:x1], t["image"][y0:y1, x0:x1]
        bad = [int(k[2]) for k in skip if k[:2] == (f["run"], f["code"])]
        for y in _starts(lab.shape[0]):
            for x in _starts(lab.shape[1]):
                sl = (slice(y, y + PATCH), slice(x, x + PATCH))
                a, b = lab[sl], img[sl]
                pad = [(0, PATCH - n) for n in a.shape]
                n = len(np.unique(a[a > 0]))
                why = "outline skipped" if np.isin(a, bad).any() else "too few cells" if n < min_cells else ""
                crops.append(dict(field=f["code"], run=f["run"], image=f["image"], y=y, x=x, cells=n, left_out=why,
                                  data=None if why else (np.pad(b, pad), np.pad(a, pad))))
    good = [c for c in crops if c["data"]]
    groups = sorted({(c["run"], c["field"]) for c in good})                        # crops of one field stay together
    random.Random(seed).shuffle(groups)
    if len(groups) < 2:
        raise SystemExit(f"{len(good)} usable crops from {len(groups)} fields: at least 2 fields are needed.")
    in_val = set(groups[:max(1, round(val * len(groups)))])
    for part in ("train", "val"):
        for kind in ("images", "labels"):
            d = out / part / kind
            d.mkdir(parents=True, exist_ok=True)
            for old in d.glob("*.tif"):
                old.unlink()
    for i, c in enumerate(good):
        c["split"] = "val" if (c["run"], c["field"]) in in_val else "train"
        c["file"] = f"{i:04d}_{c['field']}.tif"
        rv._write_tif(out / c["split"] / "images" / c["file"], c["data"][0].astype(np.uint8), None)
        _, inv = np.unique(c["data"][1], return_inverse=True)
        rv._write_tif(out / c["split"] / "labels" / c["file"], inv.reshape(PATCH, PATCH).astype(np.uint16), None)
    cols = ["split", "file", "run", "field", "image", "y", "x", "cells", "left_out"]
    tiling.write_csv_rows(out / "crops.csv", cols, [{k: c.get(k, "") for k in cols} for c in crops])
    info = dict(made_at=f"{datetime.now():%Y-%m-%d %H:%M}", patch=PATCH, hold_out=list(hold_out),
                trained_on=sorted({c["image"] for c in good}), runs=sorted({c["run"] for c in good}),
                **{f"{p}_{k}": v for p in ("train", "val") for k, v in
                   (("crops", sum(c["split"] == p for c in good)), ("cells", sum(c["cells"] for c in good if c["split"] == p)))},
                crops_left_out={w: sum(c["left_out"] == w for c in crops) for w in ("outline skipped", "too few cells")})
    (out / "export.json").write_text(json.dumps(info, indent=1))
    return info


# ---------------------------------------------------------------- 3. train
def train(training, name: str, model: str = "hvit_b_cells", epochs: int = 50, batch: int = 1, lr: float = 1e-5,
          freeze_encoder: bool = False, iterations: int | None = None, device=None, workers: int = 4,
          objects: int = 20) -> Path:
    """Both parts of micro-SAM at once (the one that finds cells and the one that answers clicks), on a shared
    encoder -> one file, `<training>/checkpoints/<name>/best.pt`, for the batch run, refine and napari."""
    from micro_sam.v2.training import train_joint_sam2
    from micro_sam.v2.training.loaders import default_sam2_loader
    out = Path(training).expanduser().resolve()
    folder = out / "checkpoints" / name
    if folder.exists():
        raise SystemExit(f"{folder} exists: choose another --name.")
    loaders = {p: default_sam2_loader(sorted(map(str, (out / p / "images").glob("*.tif"))), None,
                                      sorted(map(str, (out / p / "labels").glob("*.tif"))), None,
                                      patch_shape=(PATCH, PATCH), mode="joint", batch_size=batch, num_workers=workers,
                                      is_train=p == "train") for p in ("train", "val")}
    train_joint_sam2(name=name, model_type=model, train_loader=loaders["train"], val_loader=loaders["val"],
                     n_epochs=epochs, n_iterations=iterations, early_stopping=10, max_num_objects=objects, lr=lr,
                     freeze=["image_encoder"] if freeze_encoder else None, device=device, save_root=str(out))
    best = folder / "best.pt"
    data = json.loads((out / "export.json").read_text())
    use = dict(start_model=model, epochs=epochs, iterations=iterations, batch=batch, lr=lr, freeze_encoder=freeze_encoder, **data)
    (folder / "training.json").write_text(json.dumps(use, indent=1))     # what this model learned from (models.py release)
    (folder / "MODEL.md").write_text(f"# Fine-tuned micro-SAM: {name}\n\nTrained {datetime.now():%Y-%m-%d %H:%M}. File: `best.pt`\n\n"
                                     "| Setting | Value |\n|---|---|\n" + "\n".join(f"| {k} | {v} |" for k, v in use.items()) + "\n")
    return best


# ---------------------------------------------------------------- 4. score
def score(run, truth, images=()) -> list[dict]:
    """A run's counted cells against the reviewed tiles of `truth` (the run that was reviewed). The two runs must
    have the same tile grid. `area_ratio` compares with the hand traces."""
    run, rdir = Path(run).expanduser().resolve(), rv.review_dir(truth)
    grid = {(r["sample"], r["tile"]): r for r in rv.tile_rows(run)}
    checks, out = rv.read_checks(rdir), []
    for q in _saved(rdir):
        if images and not any(i.lower() in q["image"].lower() for i in images):
            continue
        t = rv.load_tile(rdir, q["code"])
        big = re.sub(r"_f\d\d$", "", q["tile"])
        g = grid.get((q["sample"], big)) or next((r for (_, n), r in grid.items() if n == big), None)
        if g is None:
            continue
        y, x = t["tile"].y0 - tiling._as_int(g["y0"]), t["tile"].x0 - tiling._as_int(g["x0"])
        if tiling._truthy(g.get("skipped_empty")):
            lab = np.zeros(t["corrected"].shape, np.uint32)
        else:
            lab = rv._read_tif(run / "labels" / g["sample"] / f"{big}.tif")[max(0, y):, max(0, x):][:t["tile"].h, :t["tile"].w]
            ok = [tiling._as_int(c["cell"]) for c in tiling.read_csv_rows(run / "cells" / g["sample"] / f"{big}.csv")
                  if c["status"] in ("counted", "neighbour")]
            lab = np.where(np.isin(lab, ok), lab, 0)
        if min(x, y) < 0 or lab.shape != t["corrected"].shape:
            raise SystemExit(f"{q['code']}: the two runs have different tile grids.")
        c = rv.compare(lab, t["corrected"], t["tile"])
        ratio = []
        for r in checks:
            if r["code"] == q["code"] and r["status"] == "traced" and str(r["round"]) == "1":
                i = rv.object_at(lab, float(r["y"]), float(r["x"]))
                if i:
                    ratio.append(float((lab == i).sum() / rv.outline_mask(r["outline"], lab.shape).sum()))
        out.append(dict(code=q["code"], image=q["image"], profile=q.get("profile", ""), found=c["auto_cells"],
                        reviewed=c["final_cells"], matched=c["matched"], ratios=ratio))
    return out


def summary(rows) -> str:
    a, b, m = (sum(r[k] for r in rows) for k in ("found", "reviewed", "matched"))
    z = [v for r in rows for v in r["ratios"]]
    return (f"{len(rows)} tiles: {a} found, {b} reviewed ({a / max(b, 1) - 1:+.1%}), precision {m / max(a, 1):.1%}, recall {m / max(b, 1):.1%}"
            + (f", area / hand trace {np.median(z):.2f} ({len(z)} cells)" if z else ""))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("triage", help="list and flag the new outlines of reviewed runs")
    a.add_argument("training")
    a.add_argument("runs", nargs="+")
    a = sub.add_parser("export", help="write training crops")
    a.add_argument("training")
    a.add_argument("--hold-out", nargs="+", default=[], help="images (part of the name) the model must not see")
    a.add_argument("--val", type=float, default=0.2)
    a = sub.add_parser("train", help="fine-tune (needs a GPU)")
    a.add_argument("training")
    a.add_argument("--name", required=True)
    a.add_argument("--model", default="hvit_b_cells")
    a.add_argument("--epochs", type=int, default=50)
    a.add_argument("--iterations", type=int, default=None, help="stop after so many steps (for a trial)")
    a.add_argument("--batch", type=int, default=1)
    a.add_argument("--objects", type=int, default=20, help="cells clicked per step; fewer needs less memory")
    a.add_argument("--lr", type=float, default=1e-5)
    a.add_argument("--freeze-encoder", action="store_true", help="train less of the model: for few data")
    a.add_argument("--device", default=None)
    a.add_argument("--workers", type=int, default=4)
    a = sub.add_parser("score", help="compare a run with reviewed tiles")
    a.add_argument("run")
    a.add_argument("--truth", required=True)
    a.add_argument("--images", nargs="*", default=[])
    a = p.parse_args(argv)
    if a.cmd == "triage":
        rows = triage(a.training, a.runs)
        odd = sum(r["suggested"] == "check" for r in rows)
        print(f"{len(rows)} new outlines, {odd} to check -> {Path(a.training) / 'traces.csv'} and check_*.png\n"
              "Type use or skip in the decision column; an empty one follows the suggestion, and check counts as skip.")
    elif a.cmd == "export":
        print(json.dumps(export(a.training, a.hold_out, a.val), indent=1))
    elif a.cmd == "train":
        print(train(a.training, a.name, a.model, a.epochs, a.batch, a.lr, a.freeze_encoder, a.iterations, a.device, a.workers, a.objects))
    else:
        rows = score(a.run, a.truth, a.images)
        for image in sorted({r["image"] for r in rows}):
            print(f"{image}: {summary([r for r in rows if r['image'] == image])}")
        if rows:
            print("All:", summary(rows))


if __name__ == "__main__":
    main()
