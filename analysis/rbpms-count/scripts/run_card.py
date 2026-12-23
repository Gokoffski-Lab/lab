"""One page per micro-SAM run: `RUN.md` in the run folder says what was run, with which settings, what came
out and what was reviewed. Written after every batch run, `review.py count` and saved review tile.

    python scripts/run_card.py <run> [<run> ...]                   # write or refresh RUN.md
    python scripts/run_card.py <run> [<run> ...] --index RUNS.md   # and one table of all of them

Everything under "## Notes" is yours: it is kept when the page is written again."""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import tiling  # noqa: E402

MEANING = {
    "model": "micro-SAM model", "engine": "how cells are found (ais = flood from seeds)",
    "checkpoint": "fine-tuned model (version name or file; empty = micro-SAM's own)", "refine": "doubtful outlines redrawn one by one",
    "channel": "colour channel counted", "tile_px": "tile size, px", "margin_px": "tile margin (empty = from the size limit)",
    "downsample": "resolution divided by", "min_diameter_um": "smallest cell, um", "max_diameter_um": "largest unchecked cell, um",
    "min_contrast": "cell / local background, at least", "default_um_per_px": "pixel size if the file has none",
    "norm_percentiles": "contrast stretch, percentiles", "msam_tile": "micro-SAM's inner tile (empty = its default, 512)",
    "msam_halo": "its overlap (empty = its default, 128)", "labels_format": "label file version (2 = can be reviewed)"}
NOTES = "## Notes\n"


def _n(v):
    return f"{int(float(v)):,}" if v not in ("", None) else ""


def read_run(run) -> dict:
    run = Path(run).expanduser().resolve()
    info = json.loads((run / "counts" / "run.json").read_text(encoding="utf-8"))
    read = tiling.read_csv_rows
    log = tiling.last_by(read(run / "review" / "log.csv"), ("code",))
    s = dict(info.get("settings", {}))
    s.setdefault("refine", False)
    s.setdefault("min_contrast", "none")             # runs before this rule existed
    s.setdefault("labels_format", 1)
    return dict(path=run, name=f"{run.parent.name}/{run.name}", settings=s, info=info,
                images=read(run / "counts" / "image_counts.csv"), log=log, queue=read(run / "review" / "queue.csv"),
                skips=read(run / "review" / "skip.csv"), agreement=read(run / "review" / "reviewed_tiles.csv"), checks=read(run / "review" / "area_check.csv"),
                estimate=read(run / "counts" / "image_counts_estimated.csv"))


def _review_line(r: dict) -> str:
    if not r["queue"]:
        return "not queued"
    skipped = {x["code"] for x in r.get("skips", [])}
    log = [x for x in r["log"] if x["code"] not in skipped]
    n = len(r["queue"]) - len(skipped)
    tail = f", {len(skipped)} skipped" if skipped else ""
    if not log:
        return f"0 of {n} reviewed{tail}"
    return (f"**{len(log)} of {n} reviewed** ({', '.join(sorted({x['reviewer'] for x in log}))}, "
            f"last {max(x['saved_at'] for x in log)[:10]}){tail}")


def write_card(run) -> Path | None:
    """Write `<run>/RUN.md`. None when this is only a copied `review/` folder."""
    run = Path(run).expanduser().resolve()
    if not (run / "counts" / "run.json").exists():
        return None
    r, out = read_run(run), run / "RUN.md"
    notes = "\n"
    if out.exists() and NOTES in out.read_text(encoding="utf-8"):
        notes = out.read_text(encoding="utf-8").split(NOTES, 1)[1]
    i = r["info"]
    md = [f"# micro-SAM run: {r['name']}", "",
          f"- **Settings saved:** {i.get('updated_at', '?')}", f"- **Review:** {_review_line(r)}"]
    for key, text in (("labels_from", "Outlines taken from"), ("data", "Images"), ("commit", "Code version"),
                      ("checkpoint_version", "Model version"), ("checkpoint_sha256", "Model file SHA-256")):
        if i.get(key):
            md.append(f"- **{text}:** `{i[key]}`")
    md += ["", "## Parameters", "", "| Setting | Value | Meaning |", "|---|---|---|"]
    for k, v in r["settings"].items():
        v = "" if v is None else " to ".join(map(str, v)) if isinstance(v, list) else v
        md.append(f"| {k} | {v} | {MEANING.get(k, '')} |")
    md += ["", "## Automatic counts", "", "| Image | Cells | Cells/mm² tissue | Too large | Dim | Tiles | um/px | Finished |",
           "|---|--:|--:|--:|--:|--:|--:|---|"]
    for x in r["images"]:
        md.append(f"| {x['image']} | {_n(x['cells'])} | {x.get('cells_per_mm2_tissue', '')} | {_n(x.get('too_large'))} | "
                  f"{_n(x.get('dim'))} | {x['tiles_done']} of {x['tiles']} | {float(x['um_per_px'] or 0):.3f} | {x['counted_at'][:16]} |")
    if not r["images"]:
        md.append("| (no image finished) | | | | | | | |")
    if r["agreement"]:
        a = {k: sum(tiling._as_int(x[k]) for x in r["agreement"]) for k in ("auto_cells", "reviewed_cells", "matched")}
        md += ["", "## Review against the automatic count", "",
               f"{len(r['agreement'])} tiles: {a['auto_cells']:,} automatic, {a['reviewed_cells']:,} after review. "
               f"Precision {a['matched'] / max(1, a['auto_cells']):.1%}, recall {a['matched'] / max(1, a['reviewed_cells']):.1%}. "
               f"{sum(c['status'] == 'traced' for c in r['checks'])} cells traced by hand.", "",
               "| Code | Image | Profile | Automatic | Reviewed | Removed | Added | Minutes |", "|---|---|---|--:|--:|--:|--:|--:|"]
        prof, mins = {q["code"]: q.get("profile", "") for q in r["queue"]}, {x["code"]: x["minutes"] for x in r["log"]}
        md += [f"| {x['code']} | {x['image']} | {prof.get(x['code'], '')} | {x['auto_cells']} | {x['reviewed_cells']} | "
               f"{x['removed']} | {x['added']} | {mins.get(x['code'], '')} |" for x in r["agreement"]]
    if r["estimate"]:
        md += ["", "## Counts corrected from the reviewed fields", "", "| Image | Automatic | Estimate | 95% range | Fields |", "|---|--:|--:|---|--:|"]
        md += [f"| {x['image']} | {_n(x['auto_cells'])} | {_n(x['estimate'])} | {_n(x['low'])} to {_n(x['high'])} | {x['fields_reviewed']} |"
               for x in r["estimate"]]
    out.write_text("\n".join(md) + "\n\n" + NOTES + notes, encoding="utf-8")
    return out


def refresh(run) -> None:
    """`write_card` for use inside other steps: a problem with the page must never lose their work."""
    try:
        write_card(run)
    except Exception as e:                           # pragma: no cover
        print(f"RUN.md was not updated ({type(e).__name__}: {e})", file=sys.stderr)


def write_index(runs, out) -> Path:
    """One table of all runs, newest last, listing only the settings that differ between them."""
    out = Path(out).expanduser().resolve()
    rs = sorted((read_run(r) for r in runs), key=lambda r: r["info"].get("updated_at", ""))
    keys = [k for k in dict.fromkeys(k for r in rs for k in r["settings"]) if len({str(r["settings"].get(k)) for r in rs}) > 1]
    md = ["# micro-SAM runs", "", f"Written {datetime.now():%Y-%m-%d %H:%M} by `run_card.py`. Full settings are in each run's `RUN.md`.", "",
          "| Run | Date | " + " | ".join(keys) + " | Cells per image | Review |", "|---|---|" + "---|" * (len(keys) + 2)]
    for r in rs:
        cells = "<br>".join(f"{x['image']}: {_n(x['cells'])}" for x in r["images"]) or "not finished"
        link = os.path.relpath(r["path"] / "RUN.md", out.parent).replace(" ", "%20")
        md.append(f"| [{r['name']}]({link}) | {r['info'].get('updated_at', '')[:10]} | "
                  + " | ".join(str(r["settings"].get(k, "")) for k in keys) + f" | {cells} | {_review_line(r)} |")
    same = {k: v for k, v in (rs[0]["settings"] if rs else {}).items() if k not in keys and v is not None}
    md += ["", "**The same in all:** " + ", ".join(f"{k} = {v}" for k, v in same.items()), ""]
    out.write_text("\n".join(md), encoding="utf-8")
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("runs", nargs="+")
    p.add_argument("--index", default=None, help="also write one table of these runs to this file")
    a = p.parse_args(argv)
    for r in a.runs:
        print(write_card(r) or f"{r}: no counts/run.json")
    if a.index:
        print(write_index(a.runs, a.index))


if __name__ == "__main__":
    main()
