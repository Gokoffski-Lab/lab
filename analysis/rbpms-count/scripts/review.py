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
   clover centre (ONH) so the review shows which way and how far it is.
2. **Review.** In Fiji (`review_fiji.groovy`) a reviewer corrects one point per cell, saved as
   `review/points/<code>.csv`; or in napari a reviewer accepts, deletes or splits the cyan objects (clusters and dim
   objects) and fixes anything else. Saving writes `review/corrected/<code>.tif` (the corrected
   labels: one value per cell) and one line in `review/log.csv`.
3. **Count.** `count_reviewed` compares each corrected tile with the automatic one and writes
   `review/reviewed_tiles.csv` (agreement per tile). `fold_reviewed` writes
   `counts/image_counts_reviewed.csv`, where reviewed tiles replace the automatic counts.
   `stitch_retina` builds one whole-retina label TIF for viewing.

A cell belongs to the tile whose core holds its centroid (`tiling.tile_owns`), in the automatic
and the corrected labels alike, so a cell on a tile border is counted once.
"""
from __future__ import annotations

import csv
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
                 "field", "region", "distance_um", "onh_x", "onh_y"]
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
FINAL_CELL_COLUMNS = ["cell", "x_px", "y_px", "area_px", "diameter_um", "in_core"]
MATCH_IOU = 0.5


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
    if progress:
        print(f"Round {rnd}: {len(new)} tiles queued ({sum(q['pick'] == 'audit' for q in new)} audit) "
              f"-> {rdir}")
    return new


def reviewed_codes(rdir) -> set[str]:
    rdir = Path(rdir)
    return {r["code"] for r in tiling.read_csv_rows(rdir / "log.csv") + tiling.read_csv_rows(rdir / "fiji_log.csv")}


def next_code(rdir, after: str | None = None) -> str | None:
    """The first queued tile not yet saved (in queue order, after `after` when given)."""
    done = reviewed_codes(rdir)
    codes = [q["code"] for q in read_queue(rdir)]
    if after in codes:
        codes = codes[codes.index(after) + 1:] + codes[: codes.index(after)]
    return next((c for c in codes if c not in done), None)


# ---------------------------------------------------------------- 2. one tile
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
    for c in cells:
        cid = tiling._as_int(c["cell"])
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


def final_cells_table(final: np.ndarray, tile: tiling.Tile, um_per_px) -> list[dict]:
    m = mb.measure(final, np.zeros(final.shape, np.uint8))
    um = mb._plausible(um_per_px)
    own = set(owned(final, tile).tolist())
    rows = []
    for i, lid in enumerate(m["ids"]):
        px, py = tile.x0 + m["cx"][i], tile.y0 + m["cy"][i]
        rows.append(dict(cell=int(lid), x_px=round(px, 1), y_px=round(py, 1), area_px=int(m["area"][i]),
                         diameter_um=round(2 * math.sqrt(m["area"][i] / math.pi) * um, 2) if um else "",
                         in_core=int(lid) in own))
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
                          final_cells_table(final, t["tile"], t["um_per_px"]))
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
    out = []
    for q in read_queue(rdir):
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
    c = sub.add_parser("count", help="agreement per reviewed tile, and counts with reviewed tiles")
    c.add_argument("run")
    st = sub.add_parser("stitch", help="whole-image label TIF")
    st.add_argument("run")
    st.add_argument("sample")
    st.add_argument("image")
    a = p.parse_args(argv)
    if a.cmd == "queue":
        build_queue(a.run, a.tiles, a.audit, a.seed, mb.Settings(channel=a.channel), data=a.data)
    elif a.cmd == "count":
        rows = count_reviewed(a.run)
        print(f"{len(rows)} reviewed tiles -> {review_dir(a.run) / 'reviewed_tiles.csv'}")
        if (Path(a.run) / "counts" / "image_counts.csv").exists():
            imgs = fold_reviewed(a.run)
            print(f"{len(imgs)} images -> {Path(a.run) / 'counts' / 'image_counts_reviewed.csv'}")
    else:
        print(stitch_retina(a.run, a.sample, a.image))


if __name__ == "__main__":
    main()
