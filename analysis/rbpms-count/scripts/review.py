"""Human review of micro-SAM tiles: the queue, the edits, and counts from the corrected tiles.

The napari tool (`review_napari.py`) is a thin window on top of this module; everything here is
numpy + tifffile so it can be tested without napari or a GPU.

The workflow, after a batch run of `microsam_batch.py` has written `labels/`, `cells/` and
`counts/` into a run folder:

1. **Queue.** `build_queue` picks tiles to review (by default 50, spread over the retinas and over
   how many objects need review), shuffles them, and copies everything a reviewer needs into
   `<run>/review/`: the tile image, the automatic labels and the cells table, named by a code
   (`T0001`, ...). The `review/` folder alone can be copied to another computer.
   In a fields run (`sampling="fields"`) every field is queued, whole retinas at a time, with the
   clover centre (ONH) so the review shows which way and how far it is. In a whole-retina run,
   `build_fields` picks random 600 um review fields of varied profile instead (`fields`).
2. **Review.** In Fiji (`review_fiji.groovy`) a reviewer corrects one point per cell, saved as
   `review/points/<code>.csv`. Or in napari a reviewer starts from micro-SAM's cells plus the
   bright large objects (`start_labels`), checks the flagged outlines (`flag_cells`), and redraws,
   splits, adds or deletes cells. Saving writes `review/corrected/<code>.tif` (the corrected
   labels: one value per cell) and one line in `review/log.csv`. A few random cells per tile are
   then traced by hand without showing their outline (`review/area_check.csv`).
3. **Count.** `count_reviewed` compares each corrected tile with the automatic one and writes
   `review/reviewed_tiles.csv` (agreement per tile). `fold_reviewed` writes
   `counts/image_counts_reviewed.csv`, where reviewed tiles replace the automatic counts.
   `cell_areas` writes the area of every reviewed cell and `area_agreement` compares outlines with
   the hand traces.
   `stitch_retina` builds one whole-retina label TIF for viewing.

A cell belongs to the tile whose core holds its centroid (`tiling.tile_owns`), in the automatic
and the corrected labels alike, so a cell on a tile border is counted once.
"""
from __future__ import annotations

import csv
import json
import shutil
import math
import random
import sys
from datetime import datetime
from pathlib import Path
from typing import Iterable, Sequence

import numpy as np

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import microsam_batch as mb  # noqa: E402
import tiling  # noqa: E402

QUEUE_COLUMNS = ["code", "round", "pick", "sample", "image", "tile", "x0", "y0", "w", "h",
                 "core_x0", "core_y0", "core_x1", "core_y1", "is_right", "is_bottom",
                 "um_per_px", "auto_cells", "to_review", "queued_at",
                 # fields runs only: which field, and where the clover centre (ONH) is, in pixels
                 # of the whole image, so the review shows which way and how far the centre is
                 "field", "region", "distance_um", "onh_x", "onh_y",
                 # review fields (`fields`): the field's profile and how many fields/cells share it
                 "profile", "stratum_n", "stratum_cells"]
FIJI_LOG_COLUMNS = ["code", "sample", "image", "tile", "reviewer", "saved_at", "seconds",
                    "auto_cells", "removed", "added", "final_cells", "note"]
POINT_COLUMNS = ["x_px", "y_px", "origin"]          # origin: auto (kept) or added
LOG_COLUMNS = ["code", "sample", "image", "tile", "reviewer", "opened_at", "saved_at", "minutes",
               "auto_cells", "final_cells", "kept", "removed", "added", "clusters_split",
               "review_objects", "undecided", "note"]
AGREEMENT_COLUMNS = ["code", "sample", "image", "tile", "reviewer", "saved_at", "auto_cells",
                     "reviewed_cells", "difference", "matched", "removed", "added", "precision",
                     "recall", "clusters_split", "review_objects", "tool"]
REVIEWED_IMAGE_COLUMNS = ["sample", "image", "tiles", "tiles_reviewed", "auto_cells",
                          "cells", "auto_cells_in_reviewed_tiles", "reviewed_cells_in_reviewed_tiles",
                          "area_mm2", "cells_per_mm2", "tissue_mm2", "cells_per_mm2_tissue",
                          "um_per_px"]
FINAL_CELL_COLUMNS = ["cell", "x_px", "y_px", "area_px", "area_um2", "diameter_um", "in_core", "origin"]
AREA_COLUMNS = ["code", "sample", "image", "tile", *FINAL_CELL_COLUMNS]
CHECK_COLUMNS = ["code", "round", "reviewer", "saved_at", "y", "x", "status", "hand_px", "outline"]
AGREE_AREA_COLUMNS = ["code", "round", "reviewer", "y", "x", "hand_um2", "outline_um2",
                      "difference_um2", "ratio", "iou", "origin"]
REPEAT_CELLS = 30        # cells traced a second time, to measure how much hand tracing itself varies
MATCH_IOU = 0.5
SKIP_COLUMNS = ["code", "image", "reviewer", "skipped_at", "why"]
QUICK_SECONDS_PER_CELL = 0.1     # `status`: a save quicker than this per automatic cell was probably not checked
QUICK_MIN_CELLS = 50
LOW_DENSITY = 0.25               # `status`: an image under this share of the run's median density


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def review_dir(run) -> Path:
    """`<run>/review`, or the folder itself when it already is a review folder (copied alone)."""
    p = Path(run).expanduser().resolve()
    return p if (p / "queue.csv").exists() or p.name == "review" else p / "review"


# ---------------------------------------------------------------- reading a run
def _read_tif(path):
    import tifffile
    return tifffile.imread(path)


def _write_tif(path: Path, arr: np.ndarray, um_per_px=None):
    import tifffile
    path.parent.mkdir(parents=True, exist_ok=True)
    kw = {}
    um = mb._plausible(um_per_px)
    if um:
        kw = dict(resolution=(1 / um, 1 / um), metadata={"unit": "micron"})
    if arr.dtype in (np.int32, np.int64, np.uint64):
        arr = arr.astype(np.uint32)
    tifffile.imwrite(path, arr, imagej=arr.dtype in (np.uint8, np.uint16), compression="zlib", **kw)


def tile_from_row(r: dict) -> tiling.Tile:
    i = tiling._as_int
    return tiling.Tile(sample=r["sample"], image=r["image"], tile=r["tile"],
                       col=i(r.get("col")), row=i(r.get("row")), x0=i(r["x0"]), y0=i(r["y0"]),
                       w=i(r["w"]), h=i(r["h"]), core_x0=i(r["core_x0"]), core_y0=i(r["core_y0"]),
                       core_x1=i(r["core_x1"]), core_y1=i(r["core_y1"]), margin=0,
                       is_right=tiling._truthy(r.get("is_right")),
                       is_bottom=tiling._truthy(r.get("is_bottom")))


def _edges(output: Path) -> dict:
    """Which tiles sit on the right / bottom edge of their image (tiles.csv doesn't say)."""
    imgs = {(r["sample"], r["image"]): r for r in tiling.read_csv_rows(output / "counts" / "images.csv")}
    out = {}
    for (sample, image), r in imgs.items():
        w, h = tiling._as_int(r.get("width_px")), tiling._as_int(r.get("height_px"))
        out[(sample, image)] = (w, h)
    return out


def tile_rows(output) -> list[dict]:
    """The latest good row of every counted tile, with `is_right` / `is_bottom` filled in."""
    output = Path(output)
    sizes = _edges(output)
    rows = [r for r in tiling.last_by(tiling.read_csv_rows(output / "counts" / "tiles.csv"),
                                      ("sample", "tile")) if not r.get("problem")]
    for r in rows:
        w, h = sizes.get((r["sample"], r["image"]), (None, None))
        r["is_right"] = w is not None and tiling._as_int(r["core_x1"]) >= w
        r["is_bottom"] = h is not None and tiling._as_int(r["core_y1"]) >= h
    return rows


# ---------------------------------------------------------------- 1. the queue
def pick_tiles(rows: Sequence[dict], n_tiles: int = 50, audit_fraction: float = 0.05,
               min_tissue: float = 0.25, seed: int = 0, exclude: Iterable = ()) -> list[tuple[dict, str]]:
    """Choose tiles to review. Returns [(tile_row, pick)], pick = "review" or "audit", shuffled.

    - Only tiles that are at least `min_tissue` tissue (not the black border of a stitched scan).
    - "review" tiles hold objects to review. Each retina gets an equal share, and within a
      retina the tiles are taken at even steps from fewest to most review objects, so sparse
      peripheral tiles and dense central ones are both reviewed.
    - "audit" tiles (`audit_fraction` of the total, at least 1) have nothing to review: they show
      what the counter misses entirely.
    """
    rng = random.Random(seed)
    exclude = set(exclude)
    ok = []
    for r in rows:
        if (r["sample"], r["tile"]) in exclude or tiling._truthy(r.get("skipped_empty")):
            continue
        core = tiling._as_int(r.get("core_px")) or 1
        tissue = tiling._as_int(r.get("tissue_px"), core)
        if tissue / core >= min_tissue:
            ok.append(r)
    n_audit = min(max(1, round(n_tiles * audit_fraction)), n_tiles) if audit_fraction > 0 else 0
    with_review = [r for r in ok if tiling._as_int(r.get("to_review")) > 0]
    without = [r for r in ok if tiling._as_int(r.get("to_review")) == 0]
    n_audit = min(n_audit, len(without))
    n_review = min(n_tiles - n_audit, len(with_review))

    by_retina: dict[str, list[dict]] = {}
    for r in with_review:
        by_retina.setdefault(r["sample"], []).append(r)
    chosen: list[dict] = []
    if by_retina and n_review:
        share = max(1, math.ceil(n_review / len(by_retina)))
        for sample in sorted(by_retina):
            tiles = sorted(by_retina[sample], key=lambda r: (tiling._as_int(r.get("to_review")), r["tile"]))
            k = min(share, len(tiles))
            idx = sorted({round(j * (len(tiles) - 1) / max(1, k - 1)) for j in range(k)}) if k > 1 \
                else [len(tiles) // 2]
            chosen += [tiles[i] for i in idx]
        if len(chosen) > n_review:
            chosen = rng.sample(chosen, n_review)
        else:                                                   # top up from what is left
            rest = [r for r in with_review if r not in chosen]
            chosen += rng.sample(rest, min(n_review - len(chosen), len(rest)))
    picks = [(r, "review") for r in chosen] + [(r, "audit") for r in rng.sample(without, n_audit)]
    rng.shuffle(picks)
    return picks


def is_fields_run(output) -> bool:
    """Was this run made with `sampling="fields"` (12 fields per clover rather than a grid)?"""
    import json
    p = Path(output) / "counts" / "run.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8")).get("settings", {}).get("sampling") == "fields"
    return (Path(output) / "counts" / "fields.csv").exists()


def pick_fields(rows: Sequence[dict], n_tiles: int = 50, seed: int = 0,
                exclude: Iterable = ()) -> list[tuple[dict, str]]:
    """In a fields run every field is reviewed: a round takes whole retinas (all of their fields,
    so a retina's sample is never split over rounds) until the next retina would pass `n_tiles`.
    At least one retina is taken. Returns [(tile_row, "field")], shuffled."""
    rng = random.Random(seed)
    exclude = set(exclude)
    by_image: dict[tuple, list[dict]] = {}
    for r in rows:
        if (r["sample"], r["tile"]) not in exclude:
            by_image.setdefault((r["sample"], r["image"]), []).append(r)
    chosen: list[dict] = []
    for key in sorted(by_image):
        if chosen and len(chosen) + len(by_image[key]) > n_tiles:
            break
        chosen += by_image[key]
    picks = [(r, "field") for r in chosen]
    rng.shuffle(picks)
    return picks


def read_queue(rdir) -> list[dict]:
    return tiling.read_csv_rows(Path(rdir) / "queue.csv")


def find_source(info: dict, data=None) -> dict:
    """The survey row of an image, with `file` pointing at a copy under `data` when the recorded
    path does not exist here (the batch ran on another computer, e.g. HPC3)."""
    f = Path(info["file"])
    if f.exists() or data is None:
        return info
    data = Path(data).expanduser().resolve()
    for cand in (data / info["sample"] / f.name, data / f.name):
        if cand.exists():
            return {**info, "file": str(cand)}
    hits = sorted(p for p in data.rglob(f.name) if p.is_file())
    if len(hits) == 1:
        return {**info, "file": str(hits[0])}
    raise FileNotFoundError(f"{f.name} ({info['sample']}) is not in {data}" if not hits else
                            f"{f.name} is in {data} more than once: {', '.join(map(str, hits[:3]))}")


def build_queue(run, n_tiles: int = 50, audit_fraction: float = 0.05, seed: int | None = None,
                settings: "mb.Settings | None" = None, min_tissue: float = 0.25,
                progress: bool = True, data=None) -> list[dict]:
    """Add a round of tiles to `<run>/review/` (see `pick_tiles`). Tiles queued in earlier rounds
    are not picked again. Reads the original images at the paths in `counts/images.csv`; when the
    batch ran on another computer, pass `data`, the local images folder, to find them by name."""
    output = Path(run).expanduser().resolve()
    rdir = output / "review"
    s = settings or mb.Settings()
    queue = read_queue(rdir)
    rnd = 1 + max([tiling._as_int(q["round"]) for q in queue] or [0])
    seed = rnd if seed is None else seed
    queued = {(q["sample"], q["tile"]) for q in queue}
    if is_fields_run(output):            # sampling fields: review all of them, retina by retina
        picks = pick_fields(tile_rows(output), n_tiles, seed, exclude=queued)
    else:
        picks = pick_tiles(tile_rows(output), n_tiles, audit_fraction, min_tissue, seed, exclude=queued)
    if not picks:
        if progress:
            print("No tiles left to queue.")
        return []
    images = {(r["sample"], r["image"]): r for r in tiling.read_csv_rows(output / "counts" / "images.csv")}
    fields = {(f["sample"], f["tile"]): f for f in
              tiling.read_csv_rows(output / "counts" / "fields.csv")}
    centres = {(c["sample"], c["image"]): c for c in
               tiling.read_csv_rows(output / "counts" / "clover_layout.csv")}
    n0 = len(queue)
    new = []
    for i, (r, pick) in enumerate(picks):
        f = fields.get((r["sample"], r["tile"]), {})
        c = centres.get((r["sample"], r["image"]), {})
        new.append(dict({c: r.get(c, "") for c in QUEUE_COLUMNS}, code=f"T{n0 + i + 1:04d}", round=rnd,
                        pick=pick, auto_cells=r.get("cells", ""), queued_at=_now(),
                        field=f.get("field", ""), region=f.get("region", ""),
                        distance_um=f.get("distance_um", ""), onh_x=c.get("centre_x", ""),
                        onh_y=c.get("centre_y", "")))
    # one read per image: write the tile pictures and copy the automatic results
    by_image: dict[tuple, list[dict]] = {}
    for q in new:
        by_image.setdefault((q["sample"], q["image"]), []).append(q)
    for (sample, image), qs in by_image.items():
        info = images.get((sample, image))
        if not info:
            raise ValueError(f"{sample} {image} is not in counts/images.csv")
        (src,) = mb.sources_from_survey([find_source(info, data)])
        plane, um = mb.read_plane(src, tiling._as_int(info.get("channel"), s.channel) or s.channel)
        bounds = mb.normalize_bounds(plane, s.norm_percentiles)
        for q in qs:
            t = tile_from_row(q)
            win = plane[t.y0: t.y0 + t.h, t.x0: t.x0 + t.w]
            _write_tif(rdir / "images" / f"{q['code']}.tif", mb.to_uint8(win, *bounds[:2]), um)
            labels = _read_tif(output / "labels" / sample / f"{t.tile}.tif")
            if labels.shape != win.shape:
                raise ValueError(f"labels/{sample}/{t.tile}.tif is {labels.shape}, the tile window is "
                                 f"{win.shape}: this run was made before label format "
                                 f"{mb.LABELS_FORMAT}. Re-run the batch into a new output folder.")
            _write_tif(rdir / "auto" / f"{q['code']}.tif", labels, um)
            cells = tiling.read_csv_rows(output / "cells" / sample / f"{t.tile}.csv")
            tiling.write_csv_rows(rdir / "auto" / f"{q['code']}.csv", mb.CELL_COLUMNS, cells)
            q["um_per_px"] = um or q.get("um_per_px", "")
        if progress:
            print(f"  {sample} {image}: {len(qs)} tiles")
    tiling.write_csv_rows(rdir / "queue.csv", QUEUE_COLUMNS, queue + new)
    _keep_run_settings(output, rdir)
    if progress:
        print(f"Round {rnd}: {len(new)} tiles queued ({sum(q['pick'] == 'audit' for q in new)} audit) "
              f"-> {rdir}")
    return new


# ---------------------------------------------------------------- small fields, by profile
FIELD_UM = 600.0         # at least 512 px in our images (the training patch), and minutes of work, not a whole tile


def field_profile(cells: int, background: int, doubtful: int, area_mm2: float) -> str:
    """What kind of place a field is. Density decides how crowded the cells are; `doubtful` = outlines that
    were redrawn, split, or are still flagged; `background` = dim objects that were left out."""
    d = cells / area_mm2
    if cells == 0:
        return "no cells"
    name = "dense" if d >= 300 else "medium" if d >= 75 else "sparse"
    if doubtful >= max(2, 0.2 * cells):
        return name + ", doubtful outlines"
    if name != "dense" and background > 2 * cells:
        return name + ", much background"
    return name


def _fields_of_tile(r: dict, um: float) -> list[tuple[str, tuple[int, int, int, int]]]:
    """The tile's core cut into squares of about FIELD_UM: [(name, (x0, y0, x1, y1))]."""
    i = tiling._as_int
    x0, y0, x1, y1 = (i(r[k]) for k in ("core_x0", "core_y0", "core_x1", "core_y1"))
    nx, ny = (max(1, round((b - a) * um / FIELD_UM)) for a, b in ((x0, x1), (y0, y1)))
    xs, ys = np.linspace(x0, x1, nx + 1).astype(int), np.linspace(y0, y1, ny + 1).astype(int)
    return [(f"{r['tile']}_f{b}{a}", (int(xs[a]), int(ys[b]), int(xs[a + 1]), int(ys[b + 1]))) for b in range(ny) for a in range(nx)]


def build_fields(run, n_fields: int = 40, seed: int | None = None, channel: int = 1, data=None,
                 min_tissue: float = 0.5, skip: Iterable = (), only: Iterable = (), progress: bool = True) -> list[dict]:
    """Add a round of small random fields of every profile, from every image -> `<run>/review/`.

    Fields are drawn at random inside each (image, profile) group: one of every group first, so rare kinds of
    places are seen, then more from the groups with most cells, where errors change the count most. The group's size is kept with every field, which lets
    `estimate_counts` weigh them back. `skip` = other runs whose reviewed tiles are left out;
    `only` = images to use (part of the name), e.g. to leave out a retina without stained cells."""
    output = Path(run).expanduser().resolve()
    if is_fields_run(output):
        raise SystemExit(f"{output} counted sampling fields (sampling=fields): review them with "
                         "`review.py queue`, which takes every field. `fields` is for whole-retina runs.")
    rdir, s = output / "review", mb.Settings(channel=channel)
    queue = read_queue(rdir)
    rnd = 1 + max([tiling._as_int(q["round"]) for q in queue] or [0])
    rng = random.Random(rnd if seed is None else seed)
    seen = [q for q in queue]
    for other in skip:
        done = reviewed_codes(review_dir(other))
        seen += [q for q in read_queue(review_dir(other)) if q["code"] in done]
    boxes: dict[str, list] = {}
    for q in seen:
        boxes.setdefault(q["image"], []).append([tiling._as_int(q[k]) for k in ("core_x0", "core_y0", "core_x1", "core_y1")])

    by_image: dict[tuple, list[dict]] = {}
    for r in tile_rows(output):
        if not tiling._truthy(r.get("skipped_empty")) and (not only or any(o.lower() in r["image"].lower() for o in only)):
            by_image.setdefault((r["sample"], r["image"]), []).append(r)
    images = {(r["sample"], r["image"]): r for r in tiling.read_csv_rows(output / "counts" / "images.csv")}
    groups: dict[tuple, list[dict]] = {}
    planes = {}
    for key, tiles in sorted(by_image.items()):
        (src,) = mb.sources_from_survey([find_source(images[key], data)])
        plane, um = mb.read_plane(src, channel)
        um = um or s.default_um_per_px
        bounds = mb.normalize_bounds(plane, s.norm_percentiles)
        planes[key] = (src, um, bounds)
        for r in tiles:
            cells = tiling.read_csv_rows(output / "cells" / key[0] / f"{r['tile']}.csv")
            xy = np.array([[float(c["x_px"]), float(c["y_px"])] for c in cells]).reshape(-1, 2)
            for name, (x0, y0, x1, y1) in _fields_of_tile(r, um):
                tissue = float((plane[y0:y1:4, x0:x1:4] > bounds[2]).mean())
                if tissue < min_tissue:
                    continue
                inside = np.flatnonzero((xy[:, 0] >= x0) & (xy[:, 0] < x1) & (xy[:, 1] >= y0) & (xy[:, 1] < y1))
                mine = [cells[i] for i in inside if cells[i]["status"] != "neighbour"]
                n = sum(c["status"] == "counted" for c in mine)
                doubt = sum(c["status"] in ("counted", "review_cluster") and (c.get("check", "") != "" or
                            c.get("outline", "") in ("redrawn", "split") or c["status"] == "review_cluster") for c in mine)
                prof = field_profile(n, sum(c["status"] in ("review_dim", "rejected_background") for c in mine), doubt,
                                     (x1 - x0) * (y1 - y0) * (um / 1000) ** 2)
                groups.setdefault((*key, prof), []).append(dict(row=r, tile=name, core=(x0, y0, x1, y1), cells=n, review=doubt))
        del plane
    picks, left = [], {}
    for g, fs in groups.items():
        ok = [f for f in fs if not any(f["core"][0] < b[2] and b[0] < f["core"][2] and f["core"][1] < b[3] and b[1] < f["core"][3]
                                       for b in boxes.get(g[1], []))]
        rng.shuffle(ok)
        left[g] = ok
    took = dict.fromkeys(left, 0)                    # one of each group first, then more where most cells are
    weight = {g: math.sqrt(1 + sum(f["cells"] for f in groups[g])) for g in left}
    while len(picks) < n_fields and any(left.values()):
        g = max((g for g in sorted(left) if left[g]), key=lambda g: (took[g] == 0, weight[g] / (took[g] + 1)))
        picks.append((g, left[g].pop()))
        took[g] += 1
    rng.shuffle(picks)
    new = []
    for i, (g, f) in enumerate(picks):
        r, (x0, y0, x1, y1) = f["row"], f["core"]
        um = planes[g[:2]][1]
        m, j = s.margin_for(um), tiling._as_int
        wx0, wy0 = max(j(r["x0"]), x0 - m), max(j(r["y0"]), y0 - m)
        wx1, wy1 = min(j(r["x0"]) + j(r["w"]), x1 + m), min(j(r["y0"]) + j(r["h"]), y1 + m)
        new.append(dict(code=f"T{len(queue) + i + 1:04d}", round=rnd, pick="field", sample=g[0], image=g[1], tile=f["tile"],
                        x0=wx0, y0=wy0, w=wx1 - wx0, h=wy1 - wy0, core_x0=x0, core_y0=y0, core_x1=x1, core_y1=y1,
                        is_right=r["is_right"] and x1 == j(r["core_x1"]), is_bottom=r["is_bottom"] and y1 == j(r["core_y1"]),
                        um_per_px=um, auto_cells=f["cells"], to_review=f["review"], queued_at=_now(), profile=g[2],
                        stratum_n=len(groups[g]), stratum_cells=sum(q["cells"] for q in groups[g]), _row=r))
    for key in sorted({(q["sample"], q["image"]) for q in new}):
        src, um, bounds = planes[key]
        plane, _ = mb.read_plane(src, channel)
        for q in [q for q in new if (q["sample"], q["image"]) == key]:
            r, t = q["_row"], tile_from_row(q)
            sl = (slice(t.y0, t.y0 + t.h), slice(t.x0, t.x0 + t.w))
            _write_tif(rdir / "images" / f"{q['code']}.tif", mb.to_uint8(plane[sl], *bounds[:2]), um)
            oy, ox = t.y0 - tiling._as_int(r["y0"]), t.x0 - tiling._as_int(r["x0"])
            lab = _read_tif(output / "labels" / key[0] / f"{r['tile']}.tif")[oy:oy + t.h, ox:ox + t.w]
            _write_tif(rdir / "auto" / f"{q['code']}.tif", lab, um)
            here, rows = set(np.unique(lab).tolist()), []
            for c in tiling.read_csv_rows(output / "cells" / key[0] / f"{r['tile']}.csv"):
                if tiling._as_int(c["cell"]) in here:                # a cell centred in the next field is that field's
                    mine = t.core_x0 <= float(c["x_px"]) < t.core_x1 and t.core_y0 <= float(c["y_px"]) < t.core_y1
                    rows.append(c if mine else {**c, "in_core": False, "kept": False, "reason": "outside_core", "status": "neighbour"})
            tiling.write_csv_rows(rdir / "auto" / f"{q['code']}.csv", mb.CELL_COLUMNS, rows)
        del plane
    tiling.write_csv_rows(rdir / "queue.csv", QUEUE_COLUMNS, queue + new)
    _keep_run_settings(output, rdir)
    if progress:
        print(f"Round {rnd}: {len(new)} fields, {sum(q['auto_cells'] for q in new)} cells -> {rdir}")
        for image in sorted({q["image"] for q in new}):
            kinds = [q["profile"] for q in new if q["image"] == image]
            print(f"  {image}: " + "; ".join(f"{kinds.count(k)} {k}" for k in sorted(set(kinds))))
    return new


def estimate_counts(run) -> list[dict]:
    """Whole-image counts corrected from the reviewed fields -> `counts/image_counts_estimated.csv`.

    In each (image, profile) group the mean correction per field (reviewed minus automatic) is multiplied
    by the number of fields in the group and added to the automatic count. Groups with fewer than two
    reviewed fields borrow the mean and spread of the same profile in the other images (`groups_borrowed`);
    `groups_unknown` have no reviewed field of that profile anywhere and stay uncorrected.
    The 95% range only covers the sampling of fields, not a reviewer's own errors."""
    output = Path(run).expanduser().resolve()
    q = {x["code"]: x for x in read_queue(output / "review") if x.get("pick") == "field"}
    diff: dict[tuple, list[int]] = {}
    size: dict[tuple, int] = {}
    for x in q.values():
        size[(x["sample"], x["image"], x["profile"])] = tiling._as_int(x["stratum_n"])
    for a in count_reviewed(output):
        if a["code"] in q:
            diff.setdefault((a["sample"], a["image"], q[a["code"]]["profile"]), []).append(a["reviewed_cells"] - a["auto_cells"])
    out = []
    for info in tiling.read_csv_rows(output / "counts" / "image_counts.csv"):
        key = (info["sample"], info["image"])
        groups = {g: n for g, n in size.items() if g[:2] == key}
        mine = sum(len(diff.get(g, [])) for g in groups)
        if not mine:
            continue
        total, var, borrowed, unknown = 0.0, 0.0, 0, 0
        for g, n in groups.items():
            d = diff.get(g, [])
            pool = d if len(d) >= 2 else [v for h, vs in diff.items() if h[2] == g[2] for v in vs]
            if not pool:
                unknown += 1
                continue
            borrowed += len(d) < 2
            total += n * float(np.mean(d or pool))
            v = float(np.var(pool, ddof=1)) if len(pool) > 1 else float(pool[0]) ** 2
            k = max(1, len(d))
            var += n * n * v / k * max(0.0, 1 - len(d) / n)
        auto, half = tiling._as_int(info["cells"]), 1.96 * math.sqrt(var)
        tissue = tiling._as_float(info.get("tissue_mm2"))
        out.append(dict(sample=key[0], image=key[1], auto_cells=auto, estimate=round(auto + total),
                        low=max(0, round(auto + total - half)), high=round(auto + total + half), fields_reviewed=mine,
                        groups_borrowed=borrowed, groups_unknown=unknown,
                        estimate_per_mm2_tissue=round((auto + total) / tissue, 1) if tissue else ""))
    if out:
        tiling.write_csv_rows(output / "counts" / "image_counts_estimated.csv", list(out[0]), out)
    return out


def reviewed_codes(rdir) -> set[str]:
    rdir = Path(rdir)
    return {r["code"] for r in tiling.read_csv_rows(rdir / "log.csv") + tiling.read_csv_rows(rdir / "fiji_log.csv")}


def read_skips(rdir) -> dict[str, dict]:
    """Tiles taken out of the round (`review/skip.csv`), by code."""
    return {r["code"]: r for r in tiling.read_csv_rows(Path(rdir) / "skip.csv")}


def skip_tiles(run, codes: Iterable[str] = (), images: Iterable[str] = (), why: str = "",
               reviewer: str = "", undo: bool = False) -> list[str]:
    """Take queued tiles out of the round, or put them back (`undo`). A skipped tile is not offered for review
    (napari, Fiji), not counted (`count`) and not used for training (`finetune.py`), even when it was saved.
    `images` (part of the image name) takes every queued tile of those images. Returns the codes changed."""
    rdir = review_dir(run)
    queue = read_queue(rdir)
    known = {q["code"] for q in queue}
    unknown = [c for c in codes if c not in known]
    if unknown:
        raise ValueError(f"not in the queue: {', '.join(unknown)}")
    pick = set(codes) | {q["code"] for q in queue for i in images if i.lower() in q["image"].lower()}
    if images and not pick - set(codes):
        raise ValueError(f"no queued tile of {', '.join(images)}")
    skips = read_skips(rdir)
    if undo:
        changed = sorted(pick & set(skips))
        for c in changed:
            del skips[c]
    else:
        changed = sorted(pick - set(skips))
        image = {q["code"]: q["image"] for q in queue}
        for c in changed:                    # no commas: review_fiji.groovy reads csv naively
            skips[c] = dict(code=c, image=image[c], reviewer=reviewer.replace(",", ";"), skipped_at=_now(),
                            why=why.replace(",", ";").replace("\n", " ").strip())
    tiling.write_csv_rows(rdir / "skip.csv", SKIP_COLUMNS, sorted(skips.values(), key=lambda r: r["code"]))
    return changed


def next_code(rdir, after: str | None = None) -> str | None:
    """The first queued tile not yet saved or skipped (in queue order, after `after` when given)."""
    done = reviewed_codes(rdir) | set(read_skips(rdir))
    codes = [q["code"] for q in read_queue(rdir)]
    if after in codes:
        codes = codes[codes.index(after) + 1:] + codes[: codes.index(after)]
    return next((c for c in codes if c not in done), None)


# ---------------------------------------------------------------- 2. one tile
def _keep_run_settings(output: Path, rdir: Path) -> None:
    """A copy of the run's settings in `review/`, so a reviewer given only that folder still has
    the run's model and contrast rule."""
    src = Path(output) / "counts" / "run.json"
    if src.exists():
        shutil.copy2(src, Path(rdir) / "run.json")


def run_settings(rdir) -> dict:
    """The run's settings: counts/run.json next to `review/`, else the copy inside it; {} if neither."""
    rdir = Path(rdir)
    for p in (rdir.parent / "counts" / "run.json", rdir / "run.json"):
        try:
            return json.loads(p.read_text(encoding="utf-8"))["settings"]
        except (OSError, KeyError, TypeError, ValueError):
            continue
    return {}


def _min_contrast(rdir: Path) -> float:
    """The run's contrast rule, or the default when the run's settings are not there."""
    try:
        return float(run_settings(rdir)["min_contrast"])
    except (KeyError, TypeError, ValueError):
        return mb.Settings.min_contrast


def load_tile(rdir, code: str) -> dict:
    """Everything the review window shows for one tile.

    Returns image (uint8), and label images the size of the window:
    `counted` (counted cells), `clusters` and `dim` (to review), `background` (large and dim, set
    aside), `neighbours` (objects that belong to the next tile, for context), plus `core` = (y0, x0, y1, x1) of the counting area in window
    pixels, `um_per_px`, `queue` (the queue row) and `cells` (the automatic cells table).
    If the tile was saved before, `corrected` holds the saved labels."""
    rdir = Path(rdir)
    q = next((r for r in read_queue(rdir) if r["code"] == code), None)
    if q is None:
        raise KeyError(f"{code} is not in {rdir / 'queue.csv'}")
    image = _read_tif(rdir / "images" / f"{code}.tif")
    labels = _read_tif(rdir / "auto" / f"{code}.tif").astype(np.uint32)
    cells = tiling.read_csv_rows(rdir / "auto" / f"{code}.csv")
    status = np.zeros(int(labels.max(initial=0)) + 1, dtype=object)
    status[:] = ""
    dim_below = _min_contrast(rdir)
    for c in cells:
        cid = tiling._as_int(c["cell"])
        # runs made before the large_dim rule sent large background polygons to review as clusters
        if c.get("reason") == "too_large" and (tiling._as_float(c.get("contrast")) or 0) < dim_below:
            c["status"] = "rejected_background"
        if 0 < cid < len(status):
            status[cid] = c.get("status") or mb.STATUS.get(c.get("reason", ""), "")
    out = {}
    for name, st in (("counted", "counted"), ("clusters", "review_cluster"), ("dim", "review_dim"),
                     ("neighbours", "neighbour"), ("small", "rejected_small"),
                     ("background", "rejected_background")):
        lut = np.where(status == st, np.arange(len(status)), 0).astype(np.uint32)
        out[name] = lut[labels]
    t = tile_from_row(q)
    out.update(image=image, auto=labels, cells=cells, queue=q, tile=t,
               core=(t.core_y0 - t.y0, t.core_x0 - t.x0, t.core_y1 - t.y0, t.core_x1 - t.x0),
               um_per_px=mb._plausible(q.get("um_per_px")))
    corrected = rdir / "corrected" / f"{code}.tif"
    out["corrected"] = _read_tif(corrected).astype(np.uint32) if corrected.exists() else None
    return out


def centre_marker(q: dict) -> dict | None:
    """Where the clover centre (ONH) lies from a field, for the arrow drawn on review images.

    Returns None outside a fields run. Otherwise, in window pixels: `start` and `end` (y, x) of an
    arrow from the middle of the counting area to its edge, pointing at the centre, the centre
    itself (`onh`, usually far outside the window), `distance_um` from the field's middle and a
    `label` such as "ONH 1.24 mm"."""
    if not str(q.get("onh_x", "")).strip():
        return None
    t = tile_from_row(q)
    oy, ox = float(q["onh_y"]) - t.y0, float(q["onh_x"]) - t.x0
    cy = (t.core_y0 + t.core_y1) / 2 - t.y0
    cx = (t.core_x0 + t.core_x1) / 2 - t.x0
    dy, dx = oy - cy, ox - cx
    d = math.hypot(dy, dx)
    um = mb._plausible(q.get("um_per_px"))
    dist_um = d * um if um else tiling._as_float(q.get("distance_um"))
    if d < 1:
        return dict(start=(cy, cx), end=(cy, cx), onh=(oy, ox), distance_um=0.0, label="ONH")
    # the arrow ends where the ray leaves the counting area (or at the ONH, if that is closer)
    half_h, half_w = (t.core_y1 - t.core_y0) / 2, (t.core_x1 - t.core_x0) / 2
    k = min(half_w / abs(dx) if dx else math.inf, half_h / abs(dy) if dy else math.inf, 1.0)
    label = "ONH" + (f" {dist_um / 1000:.2f} mm" if dist_um else "")
    return dict(start=(cy, cx), end=(cy + dy * k, cx + dx * k), onh=(oy, ox),
                distance_um=round(dist_um, 1) if dist_um else "", label=label)


def object_at(labels: np.ndarray, y: float, x: float) -> int:
    yi, xi = int(round(y)), int(round(x))
    if 0 <= yi < labels.shape[0] and 0 <= xi < labels.shape[1]:
        return int(labels[yi, xi])
    return 0


def move_object(src: np.ndarray, dst: np.ndarray, label: int) -> int:
    """Move one object from `src` to `dst` (in place) under a new label. Returns the new label,
    or 0 when there was nothing to move. Pixels already used by another `dst` object stay theirs."""
    if label <= 0:
        return 0
    mask = src == label
    if not mask.any():
        return 0
    new = int(dst.max(initial=0)) + 1
    dst[mask & (dst == 0)] = new
    src[mask] = 0
    return new


def delete_object(labels: np.ndarray, label: int) -> bool:
    if label <= 0:
        return False
    mask = labels == label
    labels[mask] = 0
    return bool(mask.any())


def split_object(image: np.ndarray, mask: np.ndarray, cell_diameter_px: float,
                 min_fraction: float = 0.25) -> np.ndarray:
    """Split a cluster into cells: seeds at the brightness peaks (smoothed to about a third of a
    cell) at least half a cell apart, then a watershed inside the cluster.

    Returns labels 1..k over `mask` (k = 1 when no split was found). Pieces smaller than
    `min_fraction` of a typical cell's area are merged into their neighbour.
    Needs scikit-image and scipy (both come with micro-SAM)."""
    from scipy import ndimage as ndi
    from skimage.feature import peak_local_max
    from skimage.segmentation import watershed

    ys, xs = np.nonzero(mask)
    if ys.size == 0:
        return np.zeros(mask.shape, np.int32)
    pad = int(cell_diameter_px)
    y0, y1 = max(0, ys.min() - pad), min(mask.shape[0], ys.max() + pad + 1)
    x0, x1 = max(0, xs.min() - pad), min(mask.shape[1], xs.max() + pad + 1)
    m = mask[y0:y1, x0:x1]
    img = ndi.gaussian_filter(image[y0:y1, x0:x1].astype(np.float32), max(1.0, cell_diameter_px / 6))
    # brightness and distance from the cluster edge both point at cell centres
    dist = ndi.distance_transform_edt(m)
    score = img / max(float(img[m].max()), 1.0) + dist / max(float(dist.max()), 1.0)
    peaks = peak_local_max(np.where(m, score, 0), min_distance=max(2, int(cell_diameter_px / 2)),
                           labels=m.astype(np.int32), exclude_border=False)
    markers = np.zeros(m.shape, np.int32)
    for i, (py, px) in enumerate(peaks, 1):
        markers[py, px] = i
    if len(peaks) <= 1:
        pieces = m.astype(np.int32)
    else:
        pieces = watershed(-score, markers, mask=m)
        min_area = min_fraction * math.pi * (cell_diameter_px / 2) ** 2
        for _ in range(len(peaks)):                              # merge slivers into a neighbour
            ids, areas = np.unique(pieces[pieces > 0], return_counts=True)
            small = ids[areas < min_area]
            if len(ids) <= 1 or not len(small):
                break
            sid = small[0]
            ring = ndi.binary_dilation(pieces == sid) & (pieces > 0) & (pieces != sid)
            pieces[pieces == sid] = np.bincount(pieces[ring]).argmax() if ring.any() else 0
        _, pieces_flat = np.unique(pieces, return_inverse=True)
        pieces = pieces_flat.reshape(pieces.shape).astype(np.int32)   # renumber 1..k (0 stays 0)
    out = np.zeros(mask.shape, np.int32)
    out[y0:y1, x0:x1] = pieces
    return out


def cell_diameter_px(um_per_px: float | None, s: "mb.Settings | None" = None,
                     cells: Sequence[dict] = ()) -> float:
    """A typical RGC diameter in pixels, for the split helper: the median of the tile's counted
    cells when there are at least 5, else midway in the size range."""
    s = s or mb.Settings()
    um = um_per_px or s.default_um_per_px
    d = [tiling._as_float(c.get("diameter_um")) for c in cells
         if (c.get("status") or mb.STATUS.get(c.get("reason", ""))) == "counted"]
    d = [x for x in d if x]
    if len(d) >= 5:
        return float(np.median(d)) / um
    return (s.min_diameter_um + s.max_diameter_um) / 2 / um


def start_labels(t: dict) -> np.ndarray:
    """What the reviewer starts from: the counted cells plus the bright large objects. On the first
    real retina most of those were one large RGC, so leaving them out undercounts."""
    return np.where(t["counted"] > 0, t["counted"], t["clusters"]).astype(np.uint32)


def flag_cells(labels: np.ndarray, image: np.ndarray, clusters: np.ndarray, diameter_px: float,
               tile: "tiling.Tile | None" = None, min_solidity: float = 0.85) -> dict[int, str]:
    """Outlines a person should look at, {label: why}: too large for one typical cell, ragged (one
    soma plus background), or with two brightness peaks (perhaps two cells)."""
    from skimage.measure import regionprops
    own = None if tile is None else set(owned(labels, tile).tolist())
    large = set(np.unique(clusters[clusters > 0]).tolist())
    out = {}
    for p in regionprops(labels.astype(np.int32)):
        if own is not None and p.label not in own:
            continue
        why = []
        if p.label in large:
            why.append("large")
        if p.solidity < min_solidity:
            why.append("ragged")
        if split_object(image[p.slice], p.image, diameter_px).max() > 1:
            why.append("two cells?")
        if why:
            out[int(p.label)] = ", ".join(why)
    return out


def tile_flags(t: dict, labels: np.ndarray, diameter_px: float) -> dict[int, str]:
    """The outlines to look at first: what `refine.py` could not settle, or for a run without it
    every doubtful outline (`flag_cells`)."""
    if not any(c.get("outline") for c in t["cells"]):
        return flag_cells(labels, t["image"], t["clusters"], diameter_px, t["tile"])
    own = set(owned(labels, t["tile"]).tolist())
    return {i: c["check"] for c in t["cells"] if c.get("check") and (i := tiling._as_int(c["cell"])) in own}


def redraw_object(image: np.ndarray, labels: np.ndarray, y: float, x: float, diameter_px: float,
                  prompt, max_diameters: float = 4.0) -> tuple[int, str]:
    """Outline the one cell at (y, x) again, in place. `prompt(points, is_cell)` is the model: (n, 2)
    y,x points, the first on the cell, the others on its neighbours in the same outline; it returns a
    mask of the image's shape.

    Returns (new label, note). The note is "more" when the rest of the old outline holds another
    bright cell and was left as an object, "both" when the new outline swallowed a second bright
    spot (perhaps two cells still), else "". (0, "") and no change when the model gave nothing
    cell-like."""
    from scipy import ndimage as ndi
    h, w = labels.shape
    yi, xi = int(round(y)), int(round(x))
    if not (0 <= yi < h and 0 <= xi < w):
        return 0, ""
    old = int(labels[yi, xi])
    r = max(2, int(diameter_px / 4))                            # snap to the brightest spot near the pointer
    sl = (slice(max(0, yi - r), yi + r + 1), slice(max(0, xi - r), xi + r + 1))
    near = ndi.gaussian_filter(image[sl].astype(np.float32), 1.0)
    if old:
        near = np.where(labels[sl] == old, near, -1)
    py, px = np.unravel_index(int(near.argmax()), near.shape)
    py, px = py + sl[0].start, px + sl[1].start
    others = []
    if old:
        pieces = split_object(image, labels == old, diameter_px)
        smooth = ndi.gaussian_filter(image.astype(np.float32), 2.0)
        here = float(smooth[py, px])
        for k in range(1, int(pieces.max()) + 1):
            if k != pieces[py, px]:
                oy, ox = np.unravel_index(int(np.where(pieces == k, smooth, -1).argmax()), pieces.shape)
                others.append((oy, ox, float(smooth[oy, ox]) >= 0.4 * here))
    pts = np.array([(py, px)] + [o[:2] for o in others], float)
    mask = prompt(pts, np.array([1] + [0] * len(others)))
    if mask is None or not np.asarray(mask)[py, px]:
        return 0, ""
    comp, _ = ndi.label(np.asarray(mask) > 0)
    mask = ndi.binary_fill_holes(comp == comp[py, px])
    mask &= (labels == 0) | (labels == old)                     # never take pixels from another cell
    if not (0.05 < mask.sum() / (math.pi * (diameter_px / 2) ** 2) < max_diameters ** 2):
        return 0, ""
    new, note = int(labels.max(initial=0)) + 1, ""
    if old:
        rest = (labels == old) & ~mask
        labels[labels == old] = 0
        if any(bright and rest[oy, ox] for oy, ox, bright in others):
            comp, _ = ndi.label(rest)
            for oy, ox, bright in others:
                if bright and comp[oy, ox]:
                    labels[comp == comp[oy, ox]] = old
                    note = "more"
        if not note and any(bright and mask[oy, ox] for oy, ox, bright in others):
            note = "both"
    labels[mask] = new
    return new, note


def add_pieces(dst: np.ndarray, pieces: np.ndarray) -> list[int]:
    """Write each piece of `pieces` into `dst` (in place) as a new object. Returns their labels."""
    new = []
    nxt = int(dst.max(initial=0)) + 1
    for pid in np.unique(pieces[pieces > 0]):
        dst[(pieces == pid) & (dst == 0)] = nxt
        new.append(nxt)
        nxt += 1
    return new


# ---------------------------------------------------------------- comparing and counting
def owned(labels: np.ndarray, tile: tiling.Tile) -> np.ndarray:
    """Labels of the objects whose centroid this tile's core owns."""
    ids, inv = np.unique(labels.ravel(), return_inverse=True)
    if len(ids) and ids[0] == 0:
        fg = inv > 0
        ids, lab = ids[1:], inv[fg] - 1
    else:
        fg = np.ones(labels.size, bool)
        lab = inv
    if not len(ids):
        return ids
    yy, xx = np.indices(labels.shape)
    area = np.bincount(lab, minlength=len(ids)).astype(float)
    cx = np.bincount(lab, weights=xx.ravel()[fg], minlength=len(ids)) / area + tile.x0
    cy = np.bincount(lab, weights=yy.ravel()[fg], minlength=len(ids)) / area + tile.y0
    keep = np.array([tiling.tile_owns(tile, x, y) for x, y in zip(cx, cy)], bool)
    return ids[keep]


def _only(labels: np.ndarray, ids: np.ndarray) -> np.ndarray:
    return np.where(np.isin(labels, ids), labels, 0)


def compare(auto: np.ndarray, final: np.ndarray, tile: tiling.Tile,
            clusters: np.ndarray | None = None) -> dict:
    """Automatic counted cells vs corrected cells, both restricted to the cells this tile owns.

    A pair matches when their overlap is at least half of their union (IoU >= 0.5). Returns
    counts of matched / removed (automatic cells the reviewer deleted or changed) / added (cells
    the reviewer drew), precision and recall of the automatic cells, and how many review
    clusters ended up as two or more cells."""
    a = _only(auto, owned(auto, tile))
    f = _only(final, owned(final, tile))
    na, nf = len(np.unique(a[a > 0])), len(np.unique(f[f > 0]))
    matched = 0
    both = (a > 0) & (f > 0)
    if both.any():
        pairs, inter = np.unique(np.stack([a[both], f[both]]), axis=1, return_counts=True)
        area_a = dict(zip(*np.unique(a[a > 0], return_counts=True)))
        area_f = dict(zip(*np.unique(f[f > 0], return_counts=True)))
        used_a, used_f = set(), set()
        order = np.argsort(-inter)
        for k in order:
            ia, jf, n = int(pairs[0, k]), int(pairs[1, k]), int(inter[k])
            if ia in used_a or jf in used_f:
                continue
            if n / (area_a[ia] + area_f[jf] - n) >= MATCH_IOU:
                used_a.add(ia)
                used_f.add(jf)
        matched = len(used_a)
    split = 0
    if clusters is not None and clusters.any():
        c = clusters
        for cid in np.unique(c[c > 0]):
            m = c == cid
            inside = f[m]
            ids, n = np.unique(inside[inside > 0], return_counts=True)
            if not len(ids):
                continue
            area_f = np.array([(f == i).sum() for i in ids])
            if int(((n / area_f) >= 0.5).sum()) >= 2:          # two or more cells mostly inside it
                split += 1
    return dict(auto_cells=na, final_cells=nf, matched=matched, removed=na - matched,
                added=nf - matched, precision=round(matched / na, 4) if na else "",
                recall=round(matched / nf, 4) if nf else "", clusters_split=split)


def final_cells_table(final: np.ndarray, tile: tiling.Tile, um_per_px, auto=None) -> list[dict]:
    """One row per cell. `origin` (when the automatic labels are given): "auto" = micro-SAM's batch
    outline unchanged, "edited" = redrawn, split, painted or drawn during review."""
    m = mb.measure(final, np.zeros(final.shape, np.uint8))
    um = mb._plausible(um_per_px)
    own = set(owned(final, tile).tolist())
    same = set()
    if auto is not None:
        both = (final > 0) & (auto > 0)
        pairs, n = np.unique(np.stack([final[both], auto[both]]), axis=1, return_counts=True)
        fa, aa = np.bincount(final.ravel()), np.bincount(auto.ravel())
        same = {int(f) for (f, a), k in zip(pairs.T, n) if k == fa[f] == aa[a]}
    rows = []
    for i, lid in enumerate(m["ids"]):
        px, py = tile.x0 + m["cx"][i], tile.y0 + m["cy"][i]
        rows.append(dict(cell=int(lid), x_px=round(px, 1), y_px=round(py, 1), area_px=int(m["area"][i]),
                         area_um2=round(float(m["area"][i]) * um * um, 1) if um else "",
                         diameter_um=round(2 * math.sqrt(m["area"][i] / math.pi) * um, 2) if um else "",
                         in_core=int(lid) in own,
                         origin="" if auto is None else "auto" if int(lid) in same else "edited"))
    return rows


def save_review(rdir, code: str, final: np.ndarray, reviewer: str, opened_at: str,
                undecided: int = 0, note: str = "") -> dict:
    """Write the corrected tile and its line in the log. Saving again replaces the tile and adds
    a new log line (the newest one counts)."""
    rdir = Path(rdir)
    t = load_tile(rdir, code)
    final = np.asarray(final).astype(np.uint32)
    _write_tif(rdir / "corrected" / f"{code}.tif", final, t["um_per_px"])
    tiling.write_csv_rows(rdir / "corrected" / f"{code}.csv", FINAL_CELL_COLUMNS,
                          final_cells_table(final, t["tile"], t["um_per_px"], t["auto"]))
    c = compare(t["counted"], final, t["tile"], t["clusters"])
    try:
        minutes = round((datetime.now() - datetime.strptime(opened_at, "%Y-%m-%d %H:%M:%S")).total_seconds()
                        / 60, 1)
    except ValueError:
        minutes = ""
    q = t["queue"]
    row = dict(code=code, sample=q["sample"], image=q["image"], tile=q["tile"], reviewer=reviewer,
               opened_at=opened_at, saved_at=_now(), minutes=minutes, auto_cells=c["auto_cells"],
               final_cells=c["final_cells"], kept=c["matched"], removed=c["removed"], added=c["added"],
               clusters_split=c["clusters_split"],
               review_objects=len(np.unique(np.concatenate([t["clusters"][t["clusters"] > 0],
                                                            t["dim"][t["dim"] > 0]]))),
               undecided=undecided, note=note)
    log = rdir / "log.csv"
    new = not log.exists()
    with open(log, "a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=LOG_COLUMNS, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerow(row)
    return row


def read_points(rdir, code: str) -> list[dict]:
    """The points a reviewer left on one tile in Fiji (`review/points/<code>.csv`)."""
    return tiling.read_csv_rows(Path(rdir) / "points" / f"{code}.csv")


def points_review(rdir, q: dict) -> dict:
    """Counts of a tile reviewed with points in Fiji (`review_fiji.groovy`): only points inside
    the counting area count, as for cells drawn in napari."""
    t = tile_from_row(q)
    pts = [p for p in read_points(rdir, q["code"])
           if tiling.tile_owns(t, tiling._as_float(p["x_px"], -1), tiling._as_float(p["y_px"], -1))]
    auto = [c for c in tiling.read_csv_rows(Path(rdir) / "auto" / f"{q['code']}.csv")
            if (c.get("status") or mb.STATUS.get(c.get("reason", ""), "")) == "counted"
            and tiling._truthy(c.get("in_core"))]
    kept = sum(p.get("origin") == "auto" for p in pts)
    na, nf = len(auto), len(pts)
    return dict(auto_cells=na, final_cells=nf, matched=kept, removed=na - kept, added=nf - kept,
                precision=round(kept / na, 4) if na else "", recall=round(kept / nf, 4) if nf else "",
                clusters_split="")


def count_reviewed(run) -> list[dict]:
    """Agreement of the automatic count with every reviewed tile -> `review/reviewed_tiles.csv`.
    A tile can be reviewed in napari (corrected labels) or in Fiji (points); the newer counts."""
    rdir = review_dir(run)
    log = {r["code"]: r for r in tiling.last_by(tiling.read_csv_rows(rdir / "log.csv"), ("code",))}
    fiji = {r["code"]: r for r in tiling.last_by(tiling.read_csv_rows(rdir / "fiji_log.csv"), ("code",))}
    skipped = read_skips(rdir)
    out = []
    for q in read_queue(rdir):
        if q["code"] in skipped:
            continue
        nap = q["code"] in log and (rdir / "corrected" / f"{q['code']}.tif").exists()
        fj = q["code"] in fiji and (rdir / "points" / f"{q['code']}.csv").exists()
        if fj and (not nap or fiji[q["code"]].get("saved_at", "") >= log[q["code"]].get("saved_at", "")):
            c, lg = points_review(rdir, q), fiji[q["code"]]
            out.append(dict(code=q["code"], sample=q["sample"], image=q["image"], tile=q["tile"],
                            reviewer=lg.get("reviewer", ""), saved_at=lg.get("saved_at", ""),
                            auto_cells=c["auto_cells"], reviewed_cells=c["final_cells"],
                            difference=c["auto_cells"] - c["final_cells"], matched=c["matched"],
                            removed=c["removed"], added=c["added"], precision=c["precision"],
                            recall=c["recall"], clusters_split="", review_objects="", tool="fiji"))
            continue
        if not nap:
            continue
        t = load_tile(rdir, q["code"])
        c = compare(t["counted"], t["corrected"], t["tile"], t["clusters"])
        lg = log[q["code"]]
        out.append(dict(code=q["code"], sample=q["sample"], image=q["image"], tile=q["tile"],
                        reviewer=lg.get("reviewer", ""), saved_at=lg.get("saved_at", ""),
                        auto_cells=c["auto_cells"], reviewed_cells=c["final_cells"],
                        difference=c["auto_cells"] - c["final_cells"], matched=c["matched"],
                        removed=c["removed"], added=c["added"], precision=c["precision"],
                        recall=c["recall"], clusters_split=c["clusters_split"],
                        review_objects=lg.get("review_objects", ""), tool="napari"))
    tiling.write_csv_rows(rdir / "reviewed_tiles.csv", AGREEMENT_COLUMNS, out)
    return out


def fold_reviewed(run) -> list[dict]:
    """Per-image counts where each reviewed tile's corrected count replaces its automatic count
    -> `counts/image_counts_reviewed.csv`. Needs the whole run folder, not only `review/`."""
    output = Path(run).expanduser().resolve()
    reviewed = {(r["sample"], r["tile"]): r for r in count_reviewed(output)}
    images = {(r["sample"], r["image"]): r for r in
              tiling.read_csv_rows(output / "counts" / "image_counts.csv")}
    groups: dict[tuple, list[dict]] = {}
    for r in tile_rows(output):
        groups.setdefault((r["sample"], r["image"]), []).append(r)
    out = []
    for key, tiles in sorted(groups.items()):
        info = images.get(key)
        if not info:                                 # image not complete in the batch yet
            continue
        auto = sum(tiling._as_int(r["cells"]) for r in tiles)
        rv = [reviewed[(r["sample"], r["tile"])] for r in tiles if (r["sample"], r["tile"]) in reviewed]
        a_in = sum(tiling._as_int(r["auto_cells"]) for r in rv)
        r_in = sum(tiling._as_int(r["reviewed_cells"]) for r in rv)
        cells = auto - a_in + r_in
        tissue = tiling._as_float(info.get("tissue_mm2"))
        area = tiling._as_float(info.get("area_mm2"))
        out.append(dict(sample=key[0], image=key[1], tiles=len(tiles), tiles_reviewed=len(rv),
                        auto_cells=auto, cells=cells, auto_cells_in_reviewed_tiles=a_in,
                        reviewed_cells_in_reviewed_tiles=r_in, area_mm2=info.get("area_mm2", ""),
                        cells_per_mm2=round(cells / area, 1) if area else "",
                        tissue_mm2=info.get("tissue_mm2", ""),
                        cells_per_mm2_tissue=round(cells / tissue, 1) if tissue else "",
                        um_per_px=info.get("um_per_px", "")))
    tiling.write_csv_rows(output / "counts" / "image_counts_reviewed.csv", REVIEWED_IMAGE_COLUMNS, out)
    if is_fields_run(output):
        mb.fold_fields(output, {k: tiling._as_int(r["reviewed_cells"]) for k, r in reviewed.items()})
    return out


# ---------------------------------------------------------------- several reviewers
def merge_reviews(run, sources) -> dict:
    """Bring reviews done on copies of `<run>/review/` (one per reviewer) back into it: corrected tiles,
    Fiji points, log lines and hand traces. A tile saved in both places keeps the newer save; every log
    line is kept. Refuses a copy whose queue names a code for another place (a different queue).
    Returns how many tiles and traces came in."""
    rdir = review_dir(run)
    queue = {q["code"]: q for q in read_queue(rdir)}
    got = dict(tiles=0, older_skipped=0, traces=0, skips=0)
    for src in sources:
        src = Path(src).expanduser().resolve()
        if (src / "review" / "queue.csv").exists():
            src = src / "review"
        if src == rdir.resolve():
            continue
        for q in read_queue(src):
            mine = queue.get(q["code"])
            if mine and (mine["sample"], mine["tile"]) != (q["sample"], q["tile"]):
                raise ValueError(f"{src}: {q['code']} is {q['tile']} there but {mine['tile']} here: not a copy "
                                 "of this queue. Queue new rounds in one place only, then copy.")
        for log_name, folder, suffixes, columns in (("log.csv", "corrected", (".tif", ".csv"), LOG_COLUMNS),
                                                     ("fiji_log.csv", "points", (".csv",), FIJI_LOG_COLUMNS)):
            here = tiling.read_csv_rows(rdir / log_name)
            seen = {(r["code"], r.get("saved_at", ""), r.get("reviewer", "")) for r in here}
            newest = {}
            for r in here:
                newest[r["code"]] = max(newest.get(r["code"], ""), r.get("saved_at", ""))
            new = [r for r in tiling.read_csv_rows(src / log_name)
                   if r["code"] in queue and (r["code"], r.get("saved_at", ""), r.get("reviewer", "")) not in seen]
            if not new:
                continue
            for code in sorted({r["code"] for r in new}):
                theirs = max(r.get("saved_at", "") for r in new if r["code"] == code)
                if theirs <= newest.get(code, ""):
                    got["older_skipped"] += 1
                    continue
                for suffix in suffixes:
                    f = src / folder / f"{code}{suffix}"
                    if f.exists():
                        (rdir / folder).mkdir(parents=True, exist_ok=True)
                        shutil.copy2(f, rdir / folder / f.name)
                got["tiles"] += 1
            # the newest line of a code must come last (`last_by`), so keep the log in time order
            tiling.write_csv_rows(rdir / log_name, columns, sorted(here + new, key=lambda r: r.get("saved_at", "")))
        skips, theirs = read_skips(rdir), read_skips(src)
        new_skips = {c: r for c, r in theirs.items() if c in queue and c not in skips}
        if new_skips:                        # a skip made on a copy comes back; an undo there does not
            got["skips"] += len(new_skips)
            tiling.write_csv_rows(rdir / "skip.csv", SKIP_COLUMNS,
                                  sorted({**skips, **new_skips}.values(), key=lambda r: r["code"]))
        checks = {_check_key(r): r for r in read_checks(rdir)}
        for r in read_checks(src):
            k = _check_key(r)
            if r["code"] in queue and (k not in checks or r.get("saved_at", "") > checks[k].get("saved_at", "")):
                got["traces"] += k not in checks
                checks[k] = r
        if checks:
            write_checks(rdir, sorted(checks.values(), key=lambda r: r.get("saved_at", "")))
    return got


def _check_key(r: dict) -> tuple:
    return (r["code"], str(r.get("round", "")), r.get("reviewer", ""), str(r.get("y", "")), str(r.get("x", "")))


# ---------------------------------------------------------------- 3. areas
def cell_areas(run) -> list[dict]:
    """Every reviewed cell this review counted, with its area -> `review/cell_areas.csv`."""
    rdir = review_dir(run)
    done, out = reviewed_codes(rdir), []
    for q in read_queue(rdir):
        if q["code"] not in done or not (rdir / "corrected" / f"{q['code']}.tif").exists():
            continue
        t = load_tile(rdir, q["code"])
        out += [dict({k: q[k] for k in ("code", "sample", "image", "tile")}, **r)
                for r in final_cells_table(t["corrected"], t["tile"], t["um_per_px"], t["auto"]) if r["in_core"]]
    tiling.write_csv_rows(rdir / "cell_areas.csv", AREA_COLUMNS, out)
    return out


def outline_mask(outline: str, shape) -> np.ndarray:
    """Pixels inside a traced outline "y x;y x;..." (pixel centres on whole numbers, as in napari)."""
    from skimage.draw import polygon
    yx = np.array([[float(v) for v in p.split()] for p in outline.split(";")])
    out = np.zeros(shape, bool)
    out[polygon(yx[:, 0], yx[:, 1], shape)] = True
    return out


def read_checks(rdir) -> list[dict]:
    return tiling.read_csv_rows(Path(rdir) / "area_check.csv")


def write_checks(rdir, rows: Sequence[dict]):
    tiling.write_csv_rows(Path(rdir) / "area_check.csv", CHECK_COLUMNS, rows)


def _spot(r: dict) -> tuple:
    return r["code"], round(float(r["y"]), 1), round(float(r["x"]), 1)


def cells_to_trace(rdir, code: str, n: int) -> list[tuple[float, float]]:
    """Random cells of a reviewed tile still to be traced by hand, up to `n` per tile: a (y, x)
    inside each. The order is fixed per tile, so a stopped session goes on where it was."""
    t = load_tile(rdir, code)
    if t["corrected"] is None:
        return []
    lab = t["corrected"]
    had = [r for r in read_checks(rdir) if r["code"] == code and str(r["round"]) == "1"]
    seen = {int(lab[int(float(r["y"])), int(float(r["x"]))]) for r in had}
    ids = sorted(int(i) for i in owned(lab, t["tile"]))
    random.Random(code).shuffle(ids)
    from scipy import ndimage as ndi
    box, out = ndi.find_objects(lab.astype(np.int32)), []
    for i in [i for i in ids if i not in seen][: max(0, n - len(had))]:
        sl = box[i - 1]
        d = ndi.distance_transform_edt(np.pad(lab[sl] == i, 1))[1:-1, 1:-1]     # the innermost pixel
        y, x = np.unravel_index(int(d.argmax()), d.shape)
        out.append((float(y + sl[0].start), float(x + sl[1].start)))
    return out


def cells_to_repeat(rdir, reviewer: str, n: int = REPEAT_CELLS) -> dict[str, list[tuple[float, float]]]:
    """The same `n` random cells for everyone, to trace a second time: {code: [(y, x), ...]}."""
    checks = read_checks(rdir)
    first = sorted({_spot(r) for r in checks if str(r["round"]) == "1" and r["status"] == "traced"})
    random.Random(7).shuffle(first)
    done = {_spot(r) for r in checks if str(r["round"]) == "2" and r["reviewer"] == reviewer}
    out: dict[str, list] = {}
    for code, y, x in first[:n]:
        if (code, y, x) not in done:
            out.setdefault(code, []).append((y, x))
    return out


def area_agreement(run) -> dict:
    """Outlines against hand traces -> `review/area_agreement.csv`. Returns the summary: mean
    difference (bias) and 95% limits of agreement, median ratio and overlap; `repeat_*` is hand
    against hand for the cells traced twice."""
    rdir = review_dir(run)
    by_code: dict[str, list[dict]] = {}
    for r in read_checks(rdir):
        if r["status"] == "traced":
            by_code.setdefault(r["code"], []).append(r)
    rows = []
    for code, rs in sorted(by_code.items()):
        t = load_tile(rdir, code)
        lab, um2 = t["corrected"], (t["um_per_px"] or 1.0) ** 2
        if lab is None:
            continue
        origin = {r["cell"]: r["origin"] for r in final_cells_table(lab, t["tile"], t["um_per_px"], t["auto"])}
        for r in rs:
            lid = object_at(lab, float(r["y"]), float(r["x"]))
            if not lid:                                  # the cell was deleted in a later review
                continue
            hand, cell = outline_mask(r["outline"], lab.shape), lab == lid
            h, c = int(hand.sum()), int(cell.sum())
            if h:
                rows.append(dict(code=code, round=r["round"], reviewer=r["reviewer"], y=r["y"], x=r["x"],
                                 hand_um2=round(h * um2, 1), outline_um2=round(c * um2, 1),
                                 difference_um2=round((c - h) * um2, 1), ratio=round(c / h, 3),
                                 iou=round(int((hand & cell).sum()) / int((hand | cell).sum()), 3),
                                 origin=origin.get(lid, "")))
    tiling.write_csv_rows(rdir / "area_agreement.csv", AGREE_AREA_COLUMNS, rows)
    one = [r for r in rows if str(r["round"]) == "1"]
    first = {_spot(r): r for r in one}
    twice = [(first[_spot(r)], r) for r in rows if str(r["round"]) == "2" and _spot(r) in first]

    def stats(a, b):
        d = np.asarray(a, float) - np.asarray(b, float)
        sd = float(d.std(ddof=1))
        return dict(n=len(d), bias=float(d.mean()), low=float(d.mean() - 1.96 * sd), high=float(d.mean() + 1.96 * sd),
                    ratio=float(np.median(np.asarray(a, float) / np.asarray(b, float))))
    out = {"cells": len(one), "rows": rows}
    if len(one) >= 3:
        out.update(stats([r["outline_um2"] for r in one], [r["hand_um2"] for r in one]),
                   iou=float(np.median([r["iou"] for r in one])))
    if len(twice) >= 3:
        out.update({f"repeat_{k}": v for k, v in
                    stats([b["hand_um2"] for _, b in twice], [a["hand_um2"] for a, _ in twice]).items()})
    return out


def plot_agreement(summary: dict, path) -> None:
    """Outline against hand trace, and the Bland-Altman plot."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    one = [r for r in summary["rows"] if str(r["round"]) == "1"]
    hand, out = (np.array([r[k] for r in one], float) for k in ("hand_um2", "outline_um2"))
    fig, ax = plt.subplots(1, 2, figsize=(9, 4), constrained_layout=True)
    top = max(hand.max(), out.max()) * 1.05
    ax[0].plot([0, top], [0, top], color="0.6", lw=1)
    ax[0].scatter(hand, out, s=14, color="#2a6fbb", alpha=0.7)
    ax[0].set(xlim=(0, top), ylim=(0, top), aspect="equal", xlabel="Hand-traced area (µm²)",
              ylabel="Outline area (µm²)", title="Outline against hand trace")
    ax[1].scatter((hand + out) / 2, out - hand, s=14, color="#2a6fbb", alpha=0.7)
    ax[1].axhline(0, color="0.6", lw=1)
    for k, ls in (("bias", "-"), ("low", "--"), ("high", "--")):
        ax[1].axhline(summary[k], color="#b5452c", lw=1.2, ls=ls)
    ax[1].set(xlabel="Mean of the two (µm²)", ylabel="Outline minus hand (µm²)",
              title=f"Bland-Altman, {len(one)} cells: mean {summary['bias']:+.0f} µm²")
    fig.savefig(path, dpi=150)
    plt.close(fig)


def stitch_retina(run, sample: str, image: str, path=None) -> Path:
    """One label TIF for a whole image: every counted cell (corrected where a tile was reviewed),
    each cell drawn whole by the tile that owns it. 32-bit, at the image's pixel size. Large:
    about 4 bytes per pixel in memory, so run it on a computer with room (HPC3)."""
    output = Path(run).expanduser().resolve()
    rdir = output / "review"
    corrected = {(q["sample"], q["tile"]): q["code"] for q in read_queue(rdir)
                 if (rdir / "corrected" / f"{q['code']}.tif").exists()}
    tiles = [r for r in tile_rows(output) if r["sample"] == sample and r["image"] == image]
    if not tiles:
        raise ValueError(f"No counted tiles for {sample} {image}")
    w = max(tiling._as_int(r["core_x1"]) for r in tiles)
    h = max(tiling._as_int(r["core_y1"]) for r in tiles)
    canvas = np.zeros((h, w), np.uint32)
    nxt = 1
    for r in tiles:
        t = tile_from_row(r)
        code = corrected.get((sample, r["tile"]))
        if code:
            lab = _read_tif(rdir / "corrected" / f"{code}.tif").astype(np.uint32)
        else:
            if tiling._truthy(r.get("skipped_empty")):
                continue
            lab = _read_tif(output / "labels" / sample / f"{r['tile']}.tif").astype(np.uint32)
            cells = tiling.read_csv_rows(output / "cells" / sample / f"{r['tile']}.csv")
            keep = np.array([tiling._as_int(c["cell"]) for c in cells
                             if (c.get("status") or mb.STATUS.get(c.get("reason", ""))) == "counted"])
            lab = _only(lab, keep)
        ids = owned(lab, t)
        if not len(ids):
            continue
        lut = np.zeros(int(lab.max()) + 1, np.uint32)
        lut[ids] = np.arange(nxt, nxt + len(ids), dtype=np.uint32)
        nxt += len(ids)
        new = lut[lab]
        view = canvas[t.y0: t.y0 + t.h, t.x0: t.x0 + t.w]
        put = (new > 0) & (view == 0)
        view[put] = new[put]
    um = mb._plausible(tiles[0].get("um_per_px"))
    path = Path(path) if path else output / "stitched" / sample / f"{image}_cells.tif"
    _write_tif(path, canvas, um)
    return path


# ---------------------------------------------------------------- where a review stands
def review_status(run, training=None) -> dict:
    """What is queued, reviewed, skipped and still open in one run, by round and by image, and what to look
    at before the reviews are used: saves too quick for the tile, objects left undecided, a log line without
    its file, images counted far below the rest of the run (staining or channel), and with `training`
    (a `finetune.py` folder) reviewed tiles not triaged yet and odd outlines without a decision."""
    rdir = review_dir(run)
    queue, skips = read_queue(rdir), read_skips(rdir)
    nap = {r["code"]: r for r in tiling.last_by(tiling.read_csv_rows(rdir / "log.csv"), ("code",))}
    fiji = {r["code"]: r for r in tiling.last_by(tiling.read_csv_rows(rdir / "fiji_log.csv"), ("code",))}
    saved, warnings = {}, []
    for q in queue:
        c = q["code"]
        lg = max((r for r in (nap.get(c), fiji.get(c)) if r), key=lambda r: r.get("saved_at", ""), default=None)
        if not lg:
            continue
        tool = "napari" if lg is nap.get(c) else "fiji"
        f = rdir / ("corrected" if tool == "napari" else "points") / f"{c}.{'tif' if tool == 'napari' else 'csv'}"
        if not f.exists():
            warnings.append(f"{c}: logged as saved but {f.relative_to(rdir)} is missing")
            continue
        saved[c] = dict(lg, tool=tool)
        if c in skips:
            continue
        auto = tiling._as_int(lg.get("auto_cells"))
        mins = tiling._as_float(lg.get("minutes"))
        secs = (None if mins is None else mins * 60) if tool == "napari" else tiling._as_float(lg.get("seconds"))
        if tiling._as_int(lg.get("undecided")):
            warnings.append(f"{c}: {lg['undecided']} objects left undecided. Open it again (--code {c}) or skip it")
        if secs is not None and auto >= QUICK_MIN_CELLS and secs < QUICK_SECONDS_PER_CELL * auto:
            warnings.append(f"{c}: saved {secs:.0f} s after opening, with {auto} cells. Checked? "
                            f"Open it again (--code {c}) or skip it")
    rounds, images = {}, {}
    for q in queue:
        c, rnd = q["code"], tiling._as_int(q.get("round")) or 1
        state = "skipped" if c in skips else "reviewed" if c in saved else "open"
        for key, d in ((rnd, rounds), (q["image"], images)):
            g = d.setdefault(key, dict(queued=0, reviewed=0, skipped=0, open=0, open_codes=[], cells=0, added=0))
            g["queued"] += 1
            g[state] += 1
            if state == "open":
                g["open_codes"].append(c)
            if state == "reviewed":
                g["cells"] += tiling._as_int(saved[c].get("final_cells"))
                g["added"] += tiling._as_int(saved[c].get("added"))
    output = rdir.parent
    counts = tiling.read_csv_rows(output / "counts" / "image_counts.csv") if rdir.name == "review" else []
    dens = {r["image"]: tiling._as_float(r.get("cells_per_mm2_tissue")) for r in counts}
    known = [v for v in dens.values() if v]
    if len(known) >= 3:
        med = float(np.median(known))
        for image, v in sorted(dens.items()):
            if v is not None and v < LOW_DENSITY * med:
                open_ = images.get(image, {}).get("open", 0)
                warnings.append(f"{image}: {v:g} cells/mm2 of tissue, under a quarter of the run's median ({med:g}). "
                                "Check its staining and colour channel before reviewing"
                                + (f" ({open_} open tiles; skip them with --images if it failed)" if open_ else ""))
    for image, g in images.items():
        if image in dens:
            g["density"] = dens[image]
    train = {}
    if training:
        tdir = Path(training).expanduser().resolve()
        me = str(output.resolve())
        done = {r["code"] for r in tiling.read_csv_rows(tdir / "fields.csv") if r["run"] == me}
        traces = [r for r in tiling.read_csv_rows(tdir / "traces.csv") if r["run"] == me]
        todo = sorted(c for c, r in saved.items() if r["tool"] == "napari" and c not in skips and c not in done)
        undecided = sum(r["suggested"] == "check" and not r["decision"].strip() for r in traces)
        train = dict(triaged=len(done), not_triaged=todo, undecided=undecided)
        if todo:
            warnings.append(f"{len(todo)} reviewed tiles not triaged yet: python scripts/finetune.py triage {tdir} <every run>")
        if undecided:
            warnings.append(f"{undecided} odd outlines without a decision in {tdir / 'traces.csv'} (they count as skip)")
    reviewers = {}
    for c, r in saved.items():
        if c not in skips:
            v = reviewers.setdefault(r.get("reviewer", ""), dict(tiles=0, last=""))
            v["tiles"] += 1
            v["last"] = max(v["last"], r.get("saved_at", ""))
    return dict(run=str(output if rdir.name == "review" else rdir), rounds=rounds, images=images,
                skips=skips, reviewers=reviewers, warnings=warnings, training=train,
                next=next((q["code"] for q in queue if q["code"] not in saved and q["code"] not in skips), None))


def _codes(codes: Sequence[str], most: int = 12) -> str:
    """T0025-T0031, T0040: runs of consecutive codes joined."""
    nums = sorted(int(c[1:]) for c in codes if c[1:].isdigit())
    parts, i = [], 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        parts.append(f"T{nums[i]:04d}" + (f"-T{nums[j]:04d}" if j > i else ""))
        i = j + 1
    return ", ".join(parts[:most]) + (f", ... ({len(nums)} in all)" if len(parts) > most else "")


def format_status(st: dict) -> str:
    out = [f"Run {st['run']}", "", f"{'Round':<8}{'queued':>8}{'reviewed':>10}{'skipped':>9}{'open':>6}  open codes"]
    for rnd, g in sorted(st["rounds"].items()):
        out.append(f"{rnd:<8}{g['queued']:>8}{g['reviewed']:>10}{g['skipped']:>9}{g['open']:>6}  {_codes(g['open_codes'])}")
    width = max([len(i) for i in st["images"]] + [5]) + 2
    out += ["", f"{'Image':<{width}}{'queued':>8}{'reviewed':>10}{'skipped':>9}{'open':>6}{'cells':>8}{'added':>7}{'auto/mm2':>10}"]
    for image, g in sorted(st["images"].items()):
        d = g.get("density")
        out.append(f"{image:<{width}}{g['queued']:>8}{g['reviewed']:>10}{g['skipped']:>9}{g['open']:>6}"
                   f"{g['cells']:>8}{g['added']:>7}{'' if d is None else f'{d:g}':>10}")
    out.append("(cells = cells in the reviewed tiles after review; added = outlines a reviewer drew; "
               "auto/mm2 = automatic count per mm2 of tissue, whole image)")
    if st["reviewers"]:
        out += ["", "Reviewers: " + "; ".join(f"{k or '?'} {v['tiles']} tiles, last {v['last'][:10]}"
                                              for k, v in sorted(st["reviewers"].items()))]
    if st["skips"]:
        by = {}
        for r in st["skips"].values():
            by.setdefault(r.get("why") or "no reason given", []).append(r["code"])
        out += ["", "Skipped:"] + [f"  {_codes(c)}: {why}" for why, c in sorted(by.items())]
    if st["training"]:
        t = st["training"]
        out += ["", f"Training folder: {t['triaged']} tiles triaged, {len(t['not_triaged'])} reviewed tiles not yet, "
                    f"{t['undecided']} odd outlines without a decision"]
    out += ["", "Check:" if st["warnings"] else "Check: nothing found"] + [f"  - {w}" for w in st["warnings"]]
    if st["next"]:
        out += ["", f"Next open tile: {st['next']}"]
    return "\n".join(out)


# ---------------------------------------------------------------- command line
def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(description="Review queue and counts for micro-SAM runs.")
    sub = p.add_subparsers(dest="cmd", required=True)
    q = sub.add_parser("queue", help="add a round of tiles to review")
    q.add_argument("run")
    q.add_argument("--tiles", type=int, default=50)
    q.add_argument("--audit", type=float, default=0.05, help="share of tiles with nothing to review")
    q.add_argument("--seed", type=int, default=None)
    q.add_argument("--channel", type=int, default=mb.Settings.channel)
    q.add_argument("--data", default=None,
                   help="images folder here, when the batch ran elsewhere (paths in images.csv differ)")
    f = sub.add_parser("fields", help="add a round of small random fields of every profile (recommended)")
    f.add_argument("run")
    f.add_argument("--fields", type=int, default=40)
    f.add_argument("--seed", type=int, default=None)
    f.add_argument("--channel", type=int, default=mb.Settings.channel)
    f.add_argument("--data", default=None, help="images folder here, when the batch ran elsewhere")
    f.add_argument("--skip-reviewed-in", nargs="*", default=[], help="other runs whose reviewed tiles are left out")
    f.add_argument("--images", nargs="*", default=[], help="only these images (part of the name)")
    c = sub.add_parser("count", help="agreement per reviewed tile, and counts with reviewed tiles")
    c.add_argument("run")
    m = sub.add_parser("merge", help="bring reviews done on copies of review/ back into the run")
    m.add_argument("run")
    m.add_argument("copies", nargs="+", help="the reviewers' review/ folders (or run folders)")
    ss = sub.add_parser("status", help="what is reviewed, skipped and open, and what to check (read only)")
    ss.add_argument("runs", nargs="+", help="run folders (or review/ folders)")
    ss.add_argument("--training", default=None, help="a finetune.py training folder: is every review triaged?")
    sk = sub.add_parser("skip", help="take queued tiles out of the round (review, counts, training), or put them back")
    sk.add_argument("run")
    sk.add_argument("codes", nargs="*", help="tile codes, e.g. T0060 T0064")
    sk.add_argument("--images", nargs="*", default=[], help="every queued tile of these images (part of the name)")
    sk.add_argument("--why", default="", help="the reason, shown to reviewers and in status")
    sk.add_argument("--reviewer", default="", help="your initials")
    sk.add_argument("--undo", action="store_true", help="put the tiles back in the round")
    st = sub.add_parser("stitch", help="whole-image label TIF")
    st.add_argument("run")
    st.add_argument("sample")
    st.add_argument("image")
    a = p.parse_args(argv)
    if a.cmd == "queue":
        build_queue(a.run, a.tiles, a.audit, a.seed, mb.Settings(channel=a.channel), data=a.data)
    elif a.cmd == "fields":
        build_fields(a.run, a.fields, a.seed, a.channel, a.data, skip=a.skip_reviewed_in, only=a.images)
    elif a.cmd == "count":
        rows = count_reviewed(a.run)
        print(f"{len(rows)} reviewed tiles -> {review_dir(a.run) / 'reviewed_tiles.csv'}")
        if (Path(a.run) / "counts" / "image_counts.csv").exists():
            imgs = fold_reviewed(a.run)
            print(f"{len(imgs)} images -> {Path(a.run) / 'counts' / 'image_counts_reviewed.csv'}")
            for e in estimate_counts(a.run):
                print(f"  {e['image']}: {e['auto_cells']} automatic, about {e['estimate']} corrected from {e['fields_reviewed']} fields "
                      f"(95% {e['low']} to {e['high']}; {e['groups_borrowed']} groups borrowed, {e['groups_unknown']} unknown)")
        areas = cell_areas(a.run)
        v = [r["area_um2"] for r in areas if r["area_um2"] != ""]
        print(f"{len(areas)} cell areas -> {review_dir(a.run) / 'cell_areas.csv'}"
              + (f" (median {np.median(v):.0f} um2)" if v else ""))
        g = area_agreement(a.run)
        if "bias" in g:
            print(f"Area check, {g['n']} cells, outline minus hand trace: mean {g['bias']:+.0f} um2 "
                  f"(95% limits {g['low']:+.0f} to {g['high']:+.0f}), median ratio {g['ratio']:.2f}, "
                  f"median overlap {g['iou']:.2f}")
            plot_agreement(g, review_dir(a.run) / "area_agreement.png")
        elif g["cells"]:
            print(f"Area check: {g['cells']} cells traced; the comparison needs at least 3")
        if "repeat_bias" in g:
            print(f"Hand tracing repeated, {g['repeat_n']} cells: mean {g['repeat_bias']:+.0f} um2 "
                  f"(95% limits {g['repeat_low']:+.0f} to {g['repeat_high']:+.0f})")
        import run_card
        run_card.refresh(a.run)
    elif a.cmd == "merge":
        g = merge_reviews(a.run, a.copies)
        print(f"{g['tiles']} reviewed tiles and {g['traces']} hand traces merged"
              + (f"; {g['older_skipped']} older than the review here, not taken" if g["older_skipped"] else "")
              + (f"; {g['skips']} skipped tiles" if g["skips"] else "")
              + f". Then: python scripts/review.py count {a.run}")
    elif a.cmd == "status":
        print("\n\n".join(format_status(review_status(r, a.training)) for r in a.runs))
    elif a.cmd == "skip":
        if not a.codes and not a.images:
            p.error("skip: name tile codes or --images")
        if not a.undo and not a.why:
            p.error("skip: say why (--why), so reviewers and the model keeper know")
        try:
            changed = skip_tiles(a.run, a.codes, a.images, a.why, a.reviewer, a.undo)
        except ValueError as e:
            p.error(f"skip: {e}")
        print(f"{len(changed)} tiles {'back in the round' if a.undo else 'skipped'}: {_codes(changed, most=50) or 'none changed'}"
              f" -> {review_dir(a.run) / 'skip.csv'}")
        if (Path(a.run) / "counts" / "run.json").exists():
            import run_card
            run_card.refresh(a.run)
    else:
        print(stitch_retina(a.run, a.sample, a.image))


if __name__ == "__main__":
    main()
