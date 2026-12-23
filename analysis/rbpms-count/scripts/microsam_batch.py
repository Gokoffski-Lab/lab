"""Batch RGC counting with micro-SAM, one tile at a time. Used by `microsam_count.ipynb`.

micro-SAM (Segment Anything for Microscopy, https://github.com/computational-cell-analytics/micro-sam)
segments every cell in an image with a model trained on light microscopy. This module runs it over
whole flat-mount images in batch:

1. **Find images.** TIFFs are read with `tifffile`. Other microscope formats (.czi, .nd2, .lif, ...)
   are read with `bioio` when it is installed; otherwise point the notebook at the single-channel
   TIFFs that the Fiji pipeline writes to `output/normalized/`.
2. **Tile.** Each image is cut into tiles with `tiling.py`, the same geometry the Fiji pipeline
   uses: the tile *cores* cover the image exactly once, and each core is padded by a margin so that
   micro-SAM sees a whole cell even when it sits on a core border. With `sampling="fields"` the
   tiles are instead the 12 sampling fields of each retina clover (3 per petal, see `clover.py`).
3. **Segment and count.** micro-SAM segments the padded window. A cell is counted by the one tile
   whose core holds its centroid, and only if its diameter is inside the size range. Every tile's
   result is appended to `counts/tiles.csv` as soon as it is done, so a run can stop and resume.
   With `refine` (the default), doubtful outlines are first asked for again one by one (`refine.py`).
4. **Fold.** Tiles add up to one row per original image in `counts/image_counts.csv`.

Only numpy and tifffile are needed to plan, measure and fold (so the tests run without a GPU or
PyTorch). micro-SAM is imported only when the model is loaded.

From a terminal (for example on HPC3 with a GPU):
    python scripts/microsam_batch.py survey --data data
    python scripts/microsam_batch.py run --data data --output output/microsam --model hvit_b_cells
    python scripts/microsam_batch.py run --data data --output output/microsam-fields --sampling fields
    # correct the outlines of a finished run, without segmenting again:
    python scripts/microsam_batch.py run --data data --output output/refined --labels-from output/microsam
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import time
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, Sequence

import numpy as np

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import tiling  # noqa: E402  (sibling module in this subproject, not a package)
import clover  # noqa: E402
import models  # noqa: E402  (shared fine-tuned models: names -> files)

TIFF_EXTS = {".tif", ".tiff", ".btf"}
OTHER_EXTS = {".czi", ".lif", ".nd2", ".oib", ".oif", ".oir", ".lsm", ".ims", ".vsi", ".ics",
              ".zvi", ".lei", ".dv", ".stk", ".nd"}
MAX_PLAUSIBLE_UM_PER_PX = 50.0     # a 72-dpi TIFF tag claims 353 um/px: treat as "no calibration"

SURVEY_COLUMNS = ["sample", "image", "file", "series", "reader", "width_px", "height_px",
                  "channels", "z", "dtype", "um_per_px", "tiles", "problem"]
TILE_COLUMNS = ["sample", "image", "tile", "row", "col", "x0", "y0", "w", "h",
                "core_x0", "core_y0", "core_x1", "core_y1", "core_px",
                "cells", "to_review", "segmented", "too_small", "too_large", "dim", "large_dim",
                "outside_core",
                "cut_by_window",
                "tissue_px", "skipped_empty", "seconds", "um_per_px", "counted_at", "problem"]
IMAGE_COLUMNS = ["sample", "image", "cells", "tiles", "tiles_done", "core_px", "um_per_px",
                 "area_mm2", "cells_per_mm2", "tissue_mm2", "cells_per_mm2_tissue",
                 "to_review", "segmented", "too_small", "too_large", "dim", "large_dim",
                 "cut_by_window", "seconds", "model", "engine", "file", "counted_at"]
CELL_COLUMNS = ["cell", "x_px", "y_px", "area_px", "diameter_um", "mean_intensity",
                "background", "contrast", "touches_window", "in_core", "kept", "reason", "status",
                "outline", "check"]

# What happens to each object: counted, sent to review in napari, or left out. Clusters (too
# large but bright) and dim objects are reviewed by a person; debris (too small) is not, and
# neither are objects both too large and too dim: on the first real retina 87% of the "too large"
# objects were dim polygons over background (median contrast 1.4, 44 um), not touching cells.
STATUS = {"": "counted", "too_large": "review_cluster", "dim": "review_dim",
          "large_dim": "rejected_background", "too_small": "rejected_small",
          "outside_core": "neighbour", "not_a_cell": "rejected_background"}
REVIEW_STATUSES = ("review_cluster", "review_dim")
# Version of the label TIFs. 2 = the whole padded window, every object, label value = the `cell`
# column of the tile's cells CSV (version 1 held only the counted cells, cropped to the core).
LABELS_FORMAT = 2

# Settings that change which cells are counted. A run refuses to mix tiles counted with different
# values of these in one output folder (see `check_settings`).
RESULT_SETTINGS = ("model", "engine", "channel", "tile_px", "margin_px", "downsample",
                   "min_diameter_um", "max_diameter_um", "min_contrast", "default_um_per_px",
                   "norm_percentiles", "msam_tile", "msam_halo", "checkpoint", "refine",
                   "sampling", "field_um", "fields_per_petal", "field_min_tissue")
SAMPLINGS = ("grid", "fields")
FIELD_COUNT_COLUMNS = ["sample", "image", "field", "tile", "petal", "position", "region",
                       "distance_um", "cells", "to_review", "area_mm2", "cells_per_mm2",
                       "tissue_fraction", "reviewed_cells", "reviewed_cells_per_mm2"]


# ---------------------------------------------------------------- settings
@dataclass
class Settings:
    """Everything a run needs to know. The notebook's Settings box fills this in."""
    model: str = "hvit_b_cells"          # micro-SAM model; hvit_t_cells is faster, hvit_l_cells larger
    engine: str = "ais"                  # "ais" (fast, decoder), "apg" (slower, most accurate), "amg"
    checkpoint: str | None = None        # path to a lab fine-tuned model, else None
    device: str | None = None            # None picks GPU (CUDA / Apple MPS) when there is one
    channel: int = 1                     # 1-based colour channel with the RBPMS stain
    tile_px: int = 2048                  # tile core size in pixels; 0 = whole image in one piece
    margin_px: int | None = None         # padding around each core; None derives it from max_diameter_um
    downsample: int = 1                  # 2 halves the resolution before segmenting (faster, for big cells)
    min_diameter_um: float = 8.0         # smaller objects are not counted (debris, nuclei fragments)
    max_diameter_um: float = 30.0        # larger objects are not counted (clumps, vessels)
    min_contrast: float = 2.5            # a cell must be this many times brighter than the local
                                         # background (as in Simple RGC); 1.0 turns the check off.
                                         # 2.5 separated speckle (<=2.3) from RBPMS cells (>=3.5) on a
                                         # stitched 0.89 um/px retina; check the pilot's histogram
    default_um_per_px: float = 0.227     # used for size limits only, when a file has no calibration
    norm_percentiles: tuple = (1.0, 99.8)  # contrast stretch, computed once per image
    msam_tile: int | None = None         # micro-SAM's own internal tiling; None = its default
    msam_halo: int | None = None
    refine: bool = True                  # redraw ragged, merged and oversized outlines one by one, and
                                         # count smooth filled cells up to 42 um (see refine.py)
    save_labels: bool = True             # write a label .tif per tile: every object, for review in napari
    save_overlays: bool = True           # write a .jpg per tile with the cells outlined
    # "grid": count the whole retina, tile by tile. "fields": count only sampling fields, 3 per
    # petal of the clover from centre to edge (see clover.py), for a quick first count and review
    sampling: str = "grid"
    field_um: float = clover.FIELD_UM    # side of a square field; 382 um = 0.146 mm², one 20x field
    fields_per_petal: int = 3
    field_min_tissue: float = 0.9        # slide a field along its petal until this much is tissue
    layout: str | None = None            # CSV of hand-placed clovers; None = <data>/clover_marks.csv
                                         # when mark_clover.py wrote one

    def margin_for(self, um_per_px: float | None) -> int:
        if self.margin_px is not None:
            return int(self.margin_px)
        um = um_per_px or self.default_um_per_px
        return int(math.ceil(self.max_diameter_um / um)) + 16

    def result_key(self) -> dict:
        d = asdict(self)
        key = {k: (list(d[k]) if isinstance(d[k], tuple) else d[k]) for k in RESULT_SETTINGS}
        key["labels_format"] = LABELS_FORMAT
        return key


# ---------------------------------------------------------------- finding and reading images
@dataclass(frozen=True)
class Source:
    sample: str
    image: str
    file: str
    series: int = 0
    reader: str = "tifffile"


def sample_of(path: Path, data: Path) -> str:
    """Retina name: the folder an image sits in, or the file name for images directly in `data`.
    Same rule (and the same comma clean-up) as the Fiji pipeline, so results can be joined."""
    name = path.stem if path.parent == data else path.parent.name
    return name.replace(",", "_")


def _animal_wanted(sample: str, animals) -> bool:
    if not animals:
        return True
    m = re.match(r"^(\d+)", sample)
    return bool(m) and m.group(1) in {str(a) for a in animals}


def find_images(data, animals: Iterable[str] | None = None) -> list[Source]:
    """Every image file under `data`, one `Source` per file (series are expanded by `survey`)."""
    data = Path(data).expanduser().resolve()
    if not data.is_dir():
        raise FileNotFoundError(f"The images folder does not exist: {data}")
    animals = list(animals or [])
    out = []
    for f in sorted(data.rglob("*")):
        ext = f.suffix.lower()
        if not f.is_file() or f.name.startswith(".") or ext not in TIFF_EXTS | OTHER_EXTS:
            continue
        sample = sample_of(f, data)
        if not _animal_wanted(sample, animals):
            continue
        out.append(Source(sample=sample, image=f.stem.replace(",", "_"), file=str(f),
                          reader="tifffile" if ext in TIFF_EXTS else "bioio"))
    return out


def _plausible(um) -> float | None:
    try:
        um = float(um)
    except (TypeError, ValueError):
        return None
    return um if 0 < um <= MAX_PLAUSIBLE_UM_PER_PX and math.isfinite(um) else None


def _tiff_um_per_px(tf) -> float | None:
    """Pixel size from OME-XML, or from ImageJ's unit + the XResolution tag. None if not calibrated."""
    if tf.ome_metadata:
        m = re.search(r'PhysicalSizeX="([0-9.eE+-]+)"', tf.ome_metadata)
        unit = re.search(r'PhysicalSizeXUnit="([^"]+)"', tf.ome_metadata)
        if m and (not unit or unit.group(1) in ("µm", "um", "micron", "µm")):
            return _plausible(m.group(1))
    page = tf.pages[0]
    ij = tf.imagej_metadata or {}
    unit = str(ij.get("unit", "")).replace("\\u00B5", "u").lower()
    res = page.tags.get("XResolution")
    if res is None or unit not in ("micron", "um", "µm", "microns", "µm"):
        return None
    num, den = res.value
    return _plausible(den / num) if num else None


def _pick_plane(arr: np.ndarray, axes: str, channel: int) -> np.ndarray:
    """One 2D plane from an array with tifffile-style axes: chosen channel, first T, max over Z."""
    axes = axes.upper()
    idx = []
    for a, n in zip(axes, arr.shape):
        if a in "YX":
            idx.append(slice(None))
        elif a in "CS":
            if channel > n:
                raise ValueError(f"channel {channel} asked for, but the image has {n} channels")
            idx.append(channel - 1)
        elif a == "Z":
            idx.append(slice(None))
        else:
            idx.append(0)
    plane = arr[tuple(idx)]
    kept = [a for a in axes if a in "YXZ"]
    if "Z" in kept:
        plane = plane.max(axis=kept.index("Z"))
        kept.remove("Z")
    if kept != ["Y", "X"]:
        plane = np.moveaxis(plane, [kept.index("Y"), kept.index("X")], [0, 1])
    return np.asarray(plane)


def _describe_tiff(path: str):
    import tifffile
    with tifffile.TiffFile(path) as tf:
        s = tf.series[0]
        shape = dict(zip(s.axes.upper(), s.shape))
        ch = shape.get("C", shape.get("S", 1))
        return [dict(series=0, width_px=shape.get("X", 0), height_px=shape.get("Y", 0),
                     channels=ch, z=shape.get("Z", 1), dtype=str(s.dtype),
                     um_per_px=_tiff_um_per_px(tf))]


def _bioio():
    try:
        from bioio import BioImage
    except ImportError as e:
        raise ImportError(
            "Reading this format needs bioio and its plugin (e.g. `pip install bioio bioio-czi "
            "bioio-nd2 bioio-lif`). Or run the Fiji notebook's Step 1 once and set DATA_FOLDER "
            "to its output/normalized folder, which holds plain TIFFs.") from e
    return BioImage


def _describe_other(path: str):
    img = _bioio()(path)
    out = []
    for i, scene in enumerate(img.scenes):
        img.set_scene(scene)
        d = img.dims
        out.append(dict(series=i, width_px=d.X, height_px=d.Y, channels=d.C, z=d.Z,
                        dtype=str(img.dtype), um_per_px=_plausible(img.physical_pixel_sizes.X)))
    return out


def read_plane(src: Source, channel: int = 1) -> tuple[np.ndarray, float | None]:
    """The 2D plane counted for `src`, and its pixel size in um (None when not calibrated)."""
    if src.reader == "tifffile":
        import tifffile
        with tifffile.TiffFile(src.file) as tf:
            s = tf.series[src.series]
            return _pick_plane(s.asarray(), s.axes, channel), _tiff_um_per_px(tf)
    img = _bioio()(src.file)
    img.set_scene(img.scenes[src.series])
    data = img.get_image_data("ZYX", T=0, C=channel - 1)
    return np.asarray(data).max(axis=0), _plausible(img.physical_pixel_sizes.X)


def survey(data, settings: Settings | None = None, animals=None) -> list[dict]:
    """One row per image series: size, channels, calibration, planned tiles, and any problem.
    Reads file headers only, so it is quick even for a big folder."""
    s = settings or Settings()
    rows = []
    for src in find_images(data, animals):
        base = dict(sample=src.sample, image=src.image, file=src.file, reader=src.reader)
        try:
            series = _describe_tiff(src.file) if src.reader == "tifffile" else _describe_other(src.file)
        except Exception as e:                                   # unreadable file: report, carry on
            rows.append({**base, "series": 0, "tiles": 0, "problem": f"{type(e).__name__}: {e}"})
            continue
        for d in series:
            name = src.image + (f"_s{d['series']}" if len(series) > 1 else "")
            row = {**base, **d, "image": name, "problem": ""}
            if s.channel > (d["channels"] or 1):
                row["problem"] = f"no channel {s.channel} (image has {d['channels']})"
            elif s.sampling == "fields":
                row["tiles"] = len(clover.PETALS) * s.fields_per_petal
            elif d["width_px"] and d["height_px"]:
                row["tiles"] = len(tiling.tile_grid(d["width_px"], d["height_px"], s.tile_px,
                                                    s.margin_for(d["um_per_px"])))
            rows.append(row)
    return rows


def sources_from_survey(rows: Iterable[dict]) -> list[Source]:
    return [Source(sample=r["sample"], image=r["image"], file=r["file"], series=int(r.get("series") or 0),
                   reader=r.get("reader", "tifffile")) for r in rows if not r.get("problem")]


# ---------------------------------------------------------------- per-tile work
def normalize_bounds(plane: np.ndarray, percentiles=(1.0, 99.8), max_samples=4_000_000):
    """Contrast-stretch limits for a whole image, so every tile of it is stretched the same way
    (a tile of mostly background is then not stretched up into noise)."""
    flat = plane.ravel()
    if flat.size > max_samples:
        flat = flat[:: flat.size // max_samples + 1]
    lo, hi = np.percentile(flat, percentiles)
    return float(lo), float(hi if hi > lo else lo + 1), float(plane.min())


def to_uint8(window: np.ndarray, lo: float, hi: float) -> np.ndarray:
    w = (window.astype(np.float32) - lo) / (hi - lo)
    return (np.clip(w, 0, 1) * 255).astype(np.uint8)


def bin_image(img: np.ndarray, f: int) -> np.ndarray:
    """Mean of f x f blocks (edges padded by repetition)."""
    if f <= 1:
        return img
    h, w = img.shape
    ph, pw = (-h) % f, (-w) % f
    img = np.pad(img, ((0, ph), (0, pw)), mode="edge").astype(np.float32)
    return img.reshape(img.shape[0] // f, f, img.shape[1] // f, f).mean(axis=(1, 3)).astype(np.uint8)


def unbin_labels(labels: np.ndarray, f: int, shape) -> np.ndarray:
    if f <= 1:
        return labels
    return np.repeat(np.repeat(labels, f, axis=0), f, axis=1)[: shape[0], : shape[1]]


def background_map(win: np.ndarray, block_px: int, percentile: float = 20.0) -> np.ndarray:
    """Local background: a low percentile of each `block_px` square, spread back over the block.

    Blocks are a few cell diameters wide, so in a field of cells the 20th percentile still lands on
    the space between them, while it follows slow changes in brightness across the retina."""
    h, w = win.shape
    b = max(8, int(block_px))
    out = np.empty((h, w), np.float32)
    for y in range(0, h, b):
        for x in range(0, w, b):
            blk = win[y:y + b, x:x + b]
            out[y:y + b, x:x + b] = np.percentile(blk, percentile)
    return out


def measure(labels: np.ndarray, intensity: np.ndarray, background: np.ndarray | None = None) -> dict:
    """Area, centroid, mean intensity, local background and window-edge contact of every label.
    numpy only.

    Returns arrays indexed 0..n-1 plus `ids` (the original label values) and `compact`, the label
    image renumbered 1..n."""
    ids, inv = np.unique(labels.ravel(), return_inverse=True)
    if ids[0] == 0:
        ids, inv = ids[1:], inv - 1          # background becomes -1
    n = len(ids)
    if n == 0:
        empty = np.zeros(0)
        return dict(ids=ids, area=empty, cx=empty, cy=empty, mean=empty, bg=empty,
                    touches=np.zeros(0, bool), compact=np.zeros(labels.shape, np.int32))
    fg = inv >= 0
    lab = inv[fg]
    yy, xx = np.indices(labels.shape)
    area = np.bincount(lab, minlength=n).astype(float)
    cx = np.bincount(lab, weights=xx.ravel()[fg], minlength=n) / area
    cy = np.bincount(lab, weights=yy.ravel()[fg], minlength=n) / area
    mean = np.bincount(lab, weights=intensity.ravel()[fg].astype(float), minlength=n) / area
    bg = (np.bincount(lab, weights=background.ravel()[fg].astype(float), minlength=n) / area
          if background is not None else np.zeros(n))
    compact = (inv + 1).reshape(labels.shape).astype(np.int32)
    edge = np.unique(np.concatenate([compact[0], compact[-1], compact[:, 0], compact[:, -1]]))
    touches = np.zeros(n, bool)
    touches[edge[edge > 0] - 1] = True
    return dict(ids=ids, area=area, cx=cx, cy=cy, mean=mean, bg=bg, touches=touches, compact=compact)


def classify(m: dict, tile: tiling.Tile, um_per_px: float, s: Settings, outline: dict | None = None,
             check: dict | None = None):
    """Decide which segmented objects this tile counts. Returns the per-cell table (as a list of
    dicts) and a boolean `kept` array aligned with `m`. `outline` and `check` come from
    `refine.refine`: an outline it vouches for may be larger than the size limit."""
    outline, check = outline or {}, check or {}
    n = len(m["ids"])
    diam_um = 2 * np.sqrt(m["area"] / np.pi) * um_per_px
    contrast = m["mean"] / np.maximum(m["bg"], 1.0)
    rows, kept = [], np.zeros(n, bool)
    for i in range(n):
        lid = int(m["ids"][i])
        px, py = tile.x0 + m["cx"][i], tile.y0 + m["cy"][i]
        in_core = tiling.tile_owns(tile, px, py)
        if not in_core:
            reason = "outside_core"
        elif diam_um[i] < s.min_diameter_um:
            reason = "too_small"
        elif check.get(lid) == "not a cell":
            reason = "not_a_cell"
        elif diam_um[i] > s.max_diameter_um and lid not in outline:
            reason = "large_dim" if contrast[i] < s.min_contrast else "too_large"
        elif contrast[i] < s.min_contrast:
            reason = "dim"
        else:
            reason = ""
        kept[i] = reason == ""
        rows.append(dict(cell=i + 1, x_px=round(px, 1), y_px=round(py, 1), area_px=int(m["area"][i]),
                         diameter_um=round(float(diam_um[i]), 2),
                         mean_intensity=round(float(m["mean"][i]), 1),
                         background=round(float(m["bg"][i]), 1),
                         contrast=round(float(contrast[i]), 3),
                         touches_window=bool(m["touches"][i]), in_core=in_core, kept=kept[i],
                         reason=reason, status=STATUS[reason],
                         outline=outline.get(lid, "auto"), check=check.get(lid, "")))
    return rows, kept


def _window_cuts(tile: tiling.Tile, img_w: int, img_h: int) -> tuple[bool, bool, bool, bool]:
    """Which sides of the padded window are inside the image (left, top, right, bottom)."""
    return (tile.x0 > 0, tile.y0 > 0, tile.x0 + tile.w < img_w, tile.y0 + tile.h < img_h)


def cut_by_window(m: dict, kept: np.ndarray, tile: tiling.Tile, img_w: int, img_h: int) -> int:
    """Counted cells that touch a window side lying inside the image. Non-zero means the margin
    is too small for these cells: raise `margin_px` or `max_diameter_um`."""
    if not kept.any():
        return 0
    c = m["compact"]
    left, top, right, bottom = _window_cuts(tile, img_w, img_h)
    sides = [c[:, 0] if left else None, c[0] if top else None,
             c[:, -1] if right else None, c[-1] if bottom else None]
    touching = np.unique(np.concatenate([s for s in sides if s is not None] or [np.zeros(0, np.int32)]))
    touching = touching[touching > 0] - 1
    return int(kept[touching].sum())


# ---------------------------------------------------------------- pictures
def outlines(labels: np.ndarray) -> np.ndarray:
    """Pixels on the border of a label."""
    b = np.zeros(labels.shape, bool)
    b[:-1] |= labels[:-1] != labels[1:]
    b[1:] |= labels[1:] != labels[:-1]
    b[:, :-1] |= labels[:, :-1] != labels[:, 1:]
    b[:, 1:] |= labels[:, 1:] != labels[:, :-1]
    return b & (labels > 0)


def overlay_rgb(gray8: np.ndarray, kept_labels: np.ndarray, rejected_labels: np.ndarray,
                max_px: int = 1600) -> np.ndarray:
    """Greyscale image with counted cells in magenta and rejected objects in cyan (same colours as
    the Fiji pipeline's overlays)."""
    f = max(1, int(math.ceil(max(gray8.shape) / max_px)))
    g, k, r = gray8[::f, ::f], kept_labels[::f, ::f], rejected_labels[::f, ::f]
    rgb = np.repeat(g[..., None], 3, axis=2)
    rgb[outlines(r)] = (0, 255, 255)
    rgb[outlines(k)] = (255, 0, 255)
    return rgb


def _save_jpg(path: Path, rgb: np.ndarray):
    from matplotlib.image import imsave           # not pyplot: leaves the notebook's plotting alone
    path.parent.mkdir(parents=True, exist_ok=True)
    imsave(path, rgb)


def _save_labels(path: Path, labels: np.ndarray, um_per_px: float | None):
    import tifffile
    path.parent.mkdir(parents=True, exist_ok=True)
    dtype = np.uint16 if labels.max(initial=0) < 65535 else np.uint32
    kw = {}
    if um_per_px:
        kw = dict(resolution=(1 / um_per_px, 1 / um_per_px), metadata={"unit": "micron"})
    tifffile.imwrite(path, labels.astype(dtype), imagej=dtype == np.uint16, compression="zlib", **kw)


# ---------------------------------------------------------------- the model
def load_segmenter(s: Settings) -> Callable[[np.ndarray], np.ndarray]:
    """Load micro-SAM once and return `segment(uint8_window) -> label image`."""
    try:
        from micro_sam.v2.automatic_segmentation import (automatic_instance_segmentation,
                                                         get_predictor_and_segmenter)
    except ImportError as e:
        raise ImportError(
            "micro-SAM (version 2 or newer) is not installed in this environment. Create it with "
            "`conda env create -f environment-microsam.yml` and choose the 'rbpms-microsam' kernel.") from e
    predictor, segmenter = get_predictor_and_segmenter(
        model_type=s.model, checkpoint=models.resolve(s.checkpoint), device=s.device,
        segmentation_mode=s.engine, is_tiled=s.msam_tile is not None and s.msam_tile > 0)
    tile_shape = None if s.msam_tile is None else (s.msam_tile, s.msam_tile)
    halo = None if s.msam_halo is None else (s.msam_halo, s.msam_halo)

    def segment(window: np.ndarray) -> np.ndarray:
        return automatic_instance_segmentation(
            predictor=predictor, segmenter=segmenter, input_path=window, ndim=2,
            tile_shape=tile_shape, halo=halo, verbose=False)
    return segment


def count_tile(plane: np.ndarray, tile: tiling.Tile, bounds, um_per_px: float | None,
               s: Settings, segment: Callable[[np.ndarray], np.ndarray], prompt: Callable | None = None):
    """Segment one padded window and count the cells its core owns.

    Returns (tile_row, cells, gray8_core, kept_core_labels, rejected_core_labels, window_labels).
    `prompt(image, points, is_cell)` is micro-SAM's click-to-segment, used when `s.refine`.
    `window_labels` covers the whole padded window and holds every object, numbered as the
    `cell` column of `cells`: this is what the label TIF saves and what review starts from."""
    t0 = time.time()
    img_h, img_w = plane.shape
    win = plane[tile.y0: tile.y0 + tile.h, tile.x0: tile.x0 + tile.w]
    gray = to_uint8(win, *bounds[:2])
    um = um_per_px or s.default_um_per_px
    row = dict(sample=tile.sample, image=tile.image, tile=tile.tile, row=tile.row, col=tile.col,
               x0=tile.x0, y0=tile.y0, w=tile.w, h=tile.h, core_x0=tile.core_x0,
               core_y0=tile.core_y0, core_x1=tile.core_x1, core_y1=tile.core_y1,
               core_px=tile.core_px, um_per_px=um_per_px or "", problem="")
    if win.min() == win.max():                                  # blank (outside the tissue scan)
        z = np.zeros(gray.shape, np.int32)
        row.update(cells=0, to_review=0, segmented=0, too_small=0, too_large=0, dim=0, large_dim=0,
                   outside_core=0,
                   cut_by_window=0, tissue_px=0, skipped_empty=True, seconds=round(time.time() - t0, 2))
        return row, [], *_core(tile, gray, z, z), z

    small = bin_image(gray, s.downsample)
    labels = unbin_labels(np.asarray(segment(small)), s.downsample, gray.shape)
    block = 3 * int(math.ceil(s.max_diameter_um / um))
    bg = background_map(win, block) if s.min_contrast > 1.0 else None
    m = measure(labels, win, bg)
    cells, kept = classify(m, tile, um, s)
    if s.refine and prompt is not None:
        import refine
        # bright enough to be a cell, and whole in this window. Neighbours' cells too: a new outline can
        # move a centroid across the core border, and both tiles must then agree on who owns it.
        bright = m["mean"] / np.maximum(m["bg"], 1.0) >= s.min_contrast if bg is not None else m["area"] > 0
        labels, outline, check = refine.refine(
            gray, labels.astype(np.int64), m["ids"][bright & ~m["touches"]], um,
            lambda pts, is_cell: prompt(gray, pts, is_cell), s.min_diameter_um, s.max_diameter_um)
        m = measure(labels, win, bg)
        cells, kept = classify(m, tile, um, s, outline, check)
    compact = m["compact"]
    keep_lut = np.concatenate([[0], np.where(kept, np.arange(1, len(kept) + 1), 0)]).astype(np.int32)
    reject_lut = np.concatenate([[0], np.where(~kept, np.arange(1, len(kept) + 1), 0)]).astype(np.int32)
    reasons = [c["reason"] for c in cells]
    row.update(cells=int(kept.sum()), segmented=len(cells),
               to_review=sum(c["status"] in REVIEW_STATUSES for c in cells),
               too_small=reasons.count("too_small"), too_large=reasons.count("too_large"),
               dim=reasons.count("dim"), large_dim=reasons.count("large_dim"),
               outside_core=reasons.count("outside_core"),
               # tissue = anything above the image's black level (stitched scans pad with exactly that)
               tissue_px=int((_core(tile, win)[0] > bounds[2]).sum()) if len(bounds) > 2 else tile.core_px,
               cut_by_window=cut_by_window(m, kept, tile, img_w, img_h),
               skipped_empty=False, seconds=round(time.time() - t0, 2))
    # outside_core objects belong to a neighbour: leave them out of this tile's pictures
    in_core = np.array([c["in_core"] for c in cells], bool)
    reject_lut[1:][~in_core] = 0
    return row, cells, *_core(tile, gray, keep_lut[compact], reject_lut[compact]), compact


def _core(tile: tiling.Tile, *arrays):
    """Crop window-sized arrays to the tile's core."""
    ys = slice(tile.core_y0 - tile.y0, tile.core_y1 - tile.y0)
    xs = slice(tile.core_x0 - tile.x0, tile.core_x1 - tile.x0)
    return tuple(a[ys, xs] for a in arrays)


# ---------------------------------------------------------------- ledgers
def _commit() -> str:
    """The code version, for the run's record ("+" = with uncommitted changes), or ""."""
    import subprocess
    try:
        git = lambda *a: subprocess.run(["git", "-C", str(SCRIPTS), *a], capture_output=True, text=True, timeout=10, check=True).stdout.strip()
        return git("rev-parse", "--short", "HEAD") + ("+" if git("status", "--porcelain", "--", ".") else "")
    except (OSError, subprocess.SubprocessError):
        return ""


def check_settings(output: Path, s: Settings, overwrite: bool = False, **record) -> None:
    """Refuse to add tiles counted with other settings to an output folder. `record` is kept in
    run.json for people (where the images came from), not compared."""
    p = output / "counts" / "run.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    new = s.result_key()
    if p.exists() and not overwrite and tiling.read_csv_rows(output / "counts" / "tiles.csv"):
        old = json.loads(p.read_text(encoding="utf-8")).get("settings", {})
        defaults = Settings().result_key()       # keys added later read as their default,
        defaults["refine"] = False               # except refine: runs made before 2026-12-16 had none
        diff = {k: (old.get(k, defaults.get(k)), new[k]) for k in new
                if old.get(k, defaults.get(k)) != new[k]}
        if diff:
            changes = ", ".join(f"{k}: {a!r} -> {b!r}" for k, (a, b) in diff.items())
            raise ValueError(
                f"{output} already holds tiles counted with other settings ({changes}). Choose a new "
                "OUTPUT_FOLDER for the new settings, or run with overwrite=True to recount everything.")
    p.write_text(json.dumps(dict(settings=new, updated_at=_now(), **record), indent=1), encoding="utf-8")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _append_tile(path: Path, row: dict) -> None:
    import csv
    new = not path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=TILE_COLUMNS, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerow({c: ("" if row.get(c) is None else row.get(c)) for c in TILE_COLUMNS})


def done_tiles(output) -> set[tuple[str, str]]:
    rows = tiling.read_csv_rows(Path(output) / "counts" / "tiles.csv")
    return {(r["sample"], r["tile"]) for r in tiling.last_by(rows, ("sample", "tile"))
            if not r.get("problem")}


def fold_images(output, survey_rows: Sequence[dict] | None = None, s: Settings | None = None,
                include_incomplete: bool = False) -> list[dict]:
    """`counts/tiles.csv` -> one row per original image, written to `counts/image_counts.csv`.

    An image is listed once all of its planned tiles are counted (unless `include_incomplete`).
    `area_mm2` and `cells_per_mm2` stay blank for images without calibration: never guessed."""
    output = Path(output)
    s = s or Settings()
    rows = [r for r in tiling.last_by(tiling.read_csv_rows(output / "counts" / "tiles.csv"),
                                      ("sample", "tile")) if not r.get("problem")]
    if survey_rows is None:
        survey_rows = tiling.read_csv_rows(output / "counts" / "images.csv")
    planned = {(r["sample"], r["image"]): r for r in survey_rows if not r.get("problem")}
    groups: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        groups.setdefault((r["sample"], r["image"]), []).append(r)
    out = []
    for key, got in groups.items():
        info = planned.get(key, {})
        n_planned = tiling._as_int(info.get("tiles"), len(got)) or len(got)
        if len(got) < n_planned and not include_incomplete:
            continue
        um = _plausible(info.get("um_per_px")) or _plausible(got[0].get("um_per_px"))
        core_px = sum(tiling._as_int(r["core_px"]) for r in got)
        cells = sum(tiling._as_int(r["cells"]) for r in got)
        area = tiling.area_mm2(core_px, um)
        tissue = tiling.area_mm2(sum(tiling._as_int(r.get("tissue_px")) for r in got), um)
        out.append(dict(
            sample=key[0], image=key[1], cells=cells, tiles=n_planned, tiles_done=len(got),
            core_px=core_px, um_per_px=um or "", area_mm2="" if area is None else round(area, 6),
            cells_per_mm2="" if not area else round(cells / area, 1),
            tissue_mm2="" if tissue is None else round(tissue, 6),
            cells_per_mm2_tissue="" if not tissue else round(cells / tissue, 1),
            **{c: sum(tiling._as_int(r.get(c)) for r in got)
               for c in ("to_review", "segmented", "too_small", "too_large", "dim", "large_dim",
                         "cut_by_window")},
            seconds=round(sum(tiling._as_float(r["seconds"], 0.0) or 0.0 for r in got), 1),
            model=s.model, engine=s.engine, file=info.get("file", ""),
            counted_at=max(r.get("counted_at", "") for r in got)))
    out.sort(key=lambda r: (r["sample"], r["image"]))
    tiling.write_csv_rows(output / "counts" / "image_counts.csv", IMAGE_COLUMNS, out)
    return out


# ---------------------------------------------------------------- the batch run
def run(data, output, settings: Settings | None = None, animals=None, overwrite: bool = False,
        segment: Callable[[np.ndarray], np.ndarray] | None = None, limit_tiles: int | None = None,
        progress: bool = True, prompt: Callable | None = None, labels_from=None) -> list[dict]:
    """Count every tile of every image under `data` (or, with `settings.sampling = "fields"`,
    only the 12 sampling fields of each clover). Tiles already in `counts/tiles.csv` are skipped,
    so this can be stopped and run again. `segment` and `prompt` replace micro-SAM (for tests).
    `labels_from` is a finished run of the same images and tile size: its outlines are used instead of
    segmenting again, so `refine` can be added to it.

    Returns the per-image rows of `counts/image_counts.csv`."""
    s = settings or Settings()
    if s.sampling not in SAMPLINGS:
        raise ValueError(f"sampling must be one of {SAMPLINGS}, not {s.sampling!r}")
    fields_mode = s.sampling == "fields"
    given = segment is not None
    output = Path(output).expanduser().resolve()
    if s.checkpoint and models.is_version_name(s.checkpoint):
        s = replace(s, checkpoint=models.pin(s.checkpoint))   # "current" -> its version, kept in run.json
    check_settings(output, s, overwrite, data=str(Path(data).expanduser().resolve()), commit=_commit(),
                   labels_from=str(Path(labels_from).expanduser().resolve()) if labels_from else None,
                   **models.describe(s.checkpoint))
    tiles_csv = output / "counts" / "tiles.csv"
    if overwrite and tiles_csv.exists():
        tiles_csv.rename(tiles_csv.with_suffix(f".{datetime.now():%Y%m%d-%H%M%S}.bak"))
    rows = survey(data, s, animals)
    tiling.write_csv_rows(output / "counts" / "images.csv", SURVEY_COLUMNS, rows)
    done = set() if overwrite else done_tiles(output)
    placed = {} if overwrite else placed_fields(output)
    overrides = clover.read_overrides(marks_file(data, s)) if fields_mode else {}

    # (source, survey row, tiles to count). In fields mode the tiles of an image without placed
    # fields are None: they are placed once the image is read.
    work = []
    for src in sources_from_survey(rows):
        info = next(r for r in rows if r["sample"] == src.sample and r["image"] == src.image)
        margin = s.margin_for(info["um_per_px"])
        if fields_mode:
            key = (src.sample, src.image)
            prev = placed.get(key)
            if prev is None or _layout_changed(prev["layout"], overrides.get(key)):
                work.append((src, info, None))
                continue
            tiles = clover.field_tiles(src.sample, src.image, prev["fields"], info["width_px"],
                                       info["height_px"], margin)
        else:
            img = tiling.SourceImage(sample=src.sample, image=src.image, width_px=info["width_px"],
                                     height_px=info["height_px"])
            tiles = tiling.plan_tiles(img, s.tile_px, margin)
        todo = [t for t in tiles if (t.sample, t.tile) not in done]
        if todo:
            work.append((src, info, todo))
    total = sum(len(t) if t is not None else len(clover.PETALS) * s.fields_per_petal
                for _, _, t in work)
    if limit_tiles is not None:
        total = min(total, limit_tiles)
    if progress:
        what = "fields" if fields_mode else "tiles"
        print(f"{sum(1 for r in rows if not r['problem'])} images, {total} {what} to count"
              f" ({len(done)} already done) -> {output}")
    if total and segment is None and labels_from is None:
        segment = load_segmenter(s)
    if total and prompt is None and s.refine and (labels_from is not None or not given):
        import refine
        prompt = refine.ClickSegmenter(s.model, s.checkpoint, s.device)

    bar = _progress(total, progress)
    n = 0
    for src, info, todo in work:
        if limit_tiles is not None and n >= limit_tiles:
            break
        try:
            plane, um = read_plane(src, s.channel)
        except Exception as e:
            for name in ([t.tile for t in todo] if todo else [src.image]):
                _append_tile(tiles_csv, dict(sample=src.sample, image=src.image, tile=name,
                                             counted_at=_now(), problem=f"read: {e}"))
            continue
        if todo is None:                                # fields mode: find the clover first
            try:
                todo = place_image_fields(output, plane, um or s.default_um_per_px, src, s,
                                          overrides.get((src.sample, src.image)),
                                          channels=tiling._as_int(info.get("channels"), 1) or 1)
            except Exception as e:
                _append_tile(tiles_csv, dict(sample=src.sample, image=src.image, tile=src.image,
                                             counted_at=_now(), problem=f"fields: {e}"))
                continue
        bounds = normalize_bounds(plane, s.norm_percentiles)
        for t in todo:
            if limit_tiles is not None and n >= limit_tiles:
                break
            try:
                seg = segment if labels_from is None else (lambda w, t=t: _old_labels(labels_from, t, w.shape))
                row, cells, gray, kept_l, rej_l, all_l = count_tile(plane, t, bounds, um, s, seg, prompt)
            except Exception as e:                       # one bad tile must not stop the batch
                _append_tile(tiles_csv, dict(sample=t.sample, image=t.image, tile=t.tile,
                                             counted_at=_now(), problem=f"{type(e).__name__}: {e}"))
                n += 1
                bar(1)
                continue
            tiling.write_csv_rows(output / "cells" / t.sample / f"{t.tile}.csv", CELL_COLUMNS, cells)
            if s.save_labels:
                _save_labels(output / "labels" / t.sample / f"{t.tile}.tif", all_l, um)
            if s.save_overlays:
                _save_jpg(output / "overlays" / t.sample / f"{t.tile}.jpg", overlay_rgb(gray, kept_l, rej_l))
            row["counted_at"] = _now()
            _append_tile(tiles_csv, row)
            n += 1
            bar(1)
    bar(0, close=True)
    out = fold_images(output, rows, s)
    if fields_mode:
        fold_fields(output)
    import run_card
    run_card.refresh(output)
    return out


# ---------------------------------------------------------------- sampling fields
MARKS_FILE = "clover_marks.csv"           # written by mark_clover.py, next to the images


def marks_file(data, s: Settings) -> Path | None:
    """The hand-made clover layouts to use: `s.layout`, else `<data>/clover_marks.csv` if any."""
    if s.layout:
        return Path(s.layout)
    p = Path(data).expanduser() / MARKS_FILE
    return p if p.exists() else None


def placed_fields(output) -> dict[tuple[str, str], dict]:
    """Fields already placed in a run: {(sample, image): {"layout": row, "fields": [rows]}}."""
    output = Path(output)
    layouts = {(r["sample"], r["image"]): r for r in
               tiling.last_by(tiling.read_csv_rows(output / "counts" / "clover_layout.csv"),
                              ("sample", "image"))}
    out: dict[tuple[str, str], dict] = {}
    for r in tiling.read_csv_rows(output / "counts" / "fields.csv"):
        key = (r["sample"], r["image"])
        if key in layouts:
            out.setdefault(key, {"layout": layouts[key], "fields": []})["fields"].append(r)
    return out


def _layout_changed(prev: dict, override: dict | None) -> bool:
    """Has a hand-made layout been added or changed since the fields of this image were placed?"""
    if not override:
        return False
    def same(a, b, tol=0.5):
        a, b = tiling._as_float(a), tiling._as_float(b)
        return a is None or (b is not None and abs(a - b) <= tol)
    if (override.get("petal_tips") or "").strip() != (prev.get("petal_tips") or "").strip():
        return True
    if not same(override.get("onh_radius_um"), prev.get("onh_radius_um") or 0):
        return True
    want = clover._angles(override.get("petal_angles"))
    have = clover._angles(prev.get("petal_angles"))
    angles_same = not want or (len(want) == len(have) and
                               all(any(clover._circ_dist(a, b) <= 0.5 for b in have) for a in want))
    return not (same(override.get("centre_x"), prev.get("centre_x"))
                and same(override.get("centre_y"), prev.get("centre_y")) and angles_same)


def place_image_fields(output: Path, plane: np.ndarray, um_per_px: float, src: Source, s: Settings,
                       override: dict | None = None, channels: int = 1) -> list[tiling.Tile]:
    """Find the clover in one image, place its fields, record them in `counts/clover_layout.csv`
    and `counts/fields.csv`, draw `fields/<sample>/<image>.jpg`, and return the field tiles.
    The tissue is found on all `channels` combined (the RBPMS channel alone misses dim parts)."""
    def planes():
        for c in range(1, channels + 1):
            yield plane if c == s.channel else read_plane(src, c)[0]
    shrunk = clover.combine_channels(planes()) if channels > 1 else None
    layout, fields, picture = clover.plan_fields(plane, um_per_px, src.sample, src.image, s.field_um,
                                                 s.fields_per_petal, s.field_min_tissue, override,
                                                 shrunk=shrunk)
    lpath, fpath = output / "counts" / "clover_layout.csv", output / "counts" / "fields.csv"
    key = (src.sample, src.image)
    old_l = [r for r in tiling.read_csv_rows(lpath) if (r["sample"], r["image"]) != key]
    old_f = [r for r in tiling.read_csv_rows(fpath) if (r["sample"], r["image"]) != key]
    tiling.write_csv_rows(lpath, clover.LAYOUT_COLUMNS, old_l + [layout])
    tiling.write_csv_rows(fpath, clover.FIELD_COLUMNS, old_f + fields)
    clover.save_overview(output / "fields" / src.sample / f"{src.image}.jpg", picture, fields,
                         f"{src.sample}  {src.image}")
    h, w = plane.shape
    return clover.field_tiles(src.sample, src.image, fields, w, h, s.margin_for(um_per_px))


def fold_fields(output, reviewed: dict | None = None) -> list[dict]:
    """One row per sampling field -> `counts/field_counts.csv`: its petal and position, the
    automatic count and density, and (from `review.py count`) the reviewed count when there is one.
    `reviewed` maps (sample, tile) to a reviewed cell count."""
    output = Path(output)
    tiles = {(r["sample"], r["tile"]): r for r in tiling.last_by(
        tiling.read_csv_rows(output / "counts" / "tiles.csv"), ("sample", "tile")) if not r.get("problem")}
    reviewed = reviewed or {}
    out = []
    for f in tiling.read_csv_rows(output / "counts" / "fields.csv"):
        t = tiles.get((f["sample"], f["tile"]))
        if t is None:
            continue
        um = _plausible(t.get("um_per_px"))
        area = tiling.area_mm2(tiling._as_int(t["core_px"]), um)
        cells = tiling._as_int(t["cells"])
        rc = reviewed.get((f["sample"], f["tile"]))
        out.append(dict({c: f.get(c, "") for c in FIELD_COUNT_COLUMNS}, cells=cells,
                        to_review=tiling._as_int(t.get("to_review")),
                        area_mm2="" if area is None else round(area, 6),
                        cells_per_mm2="" if not area else round(cells / area, 1),
                        reviewed_cells="" if rc is None else rc,
                        reviewed_cells_per_mm2="" if rc is None or not area else round(rc / area, 1)))
    out.sort(key=lambda r: (r["sample"], r["image"], r["petal"], tiling._as_int(r["position"])))
    tiling.write_csv_rows(output / "counts" / "field_counts.csv", FIELD_COUNT_COLUMNS, out)
    return out


def _old_labels(run_dir, tile: tiling.Tile, shape) -> np.ndarray:
    import tifffile
    p = Path(run_dir) / "labels" / tile.sample / f"{tile.tile}.tif"
    if not p.exists():
        raise FileNotFoundError(f"{p}: the old run has no labels for this tile")
    lab = tifffile.imread(p)
    if lab.shape != tuple(shape):
        raise ValueError(f"{p} is {lab.shape}, this tile is {tuple(shape)}: use the old run's tile size")
    return lab


def _progress(total: int, show: bool):
    if not show or not total:
        return lambda k, close=False: None
    try:
        from tqdm.auto import tqdm
        b = tqdm(total=total, unit="tile")
        return lambda k, close=False: b.close() if close else b.update(k)
    except ImportError:
        state = {"n": 0}

        def bar(k, close=False):
            state["n"] += k
            if close or state["n"] % 10 == 0:
                print(f"  {state['n']} / {total} tiles")
        return bar


def pilot(data, settings: Settings | None = None, sample: str | None = None, image: str | None = None,
          segment: Callable[[np.ndarray], np.ndarray] | None = None) -> dict:
    """Count one tile and return everything needed to look at it, without writing any files.

    Picks the first readable image (or `sample` / `image`) and, in it, the tile with the most
    stain (highest mean), so the pilot shows tissue rather than background. Pass the `segment`
    returned here back in to reuse the loaded model."""
    s = settings or Settings()
    rows = [r for r in survey(data, s) if not r["problem"]
            and (sample is None or r["sample"] == sample) and (image is None or r["image"] == image)]
    if not rows:
        raise ValueError("No readable image matches. Check DATA_FOLDER and the survey's problem column.")
    info = rows[0]
    (src,) = sources_from_survey([info])
    plane, um = read_plane(src, s.channel)
    img = tiling.SourceImage(sample=src.sample, image=src.image, width_px=plane.shape[1],
                             height_px=plane.shape[0])
    tiles = tiling.plan_tiles(img, s.tile_px, s.margin_for(um))
    best = max(tiles, key=lambda t: float(plane[t.core_y0:t.core_y1:4, t.core_x0:t.core_x1:4].mean()))
    if segment is None:
        segment = load_segmenter(s)
        if s.refine:
            import refine
            segment.prompt = refine.ClickSegmenter(s.model, s.checkpoint, s.device)
    row, cells, gray, kept_l, rej_l, all_l = count_tile(
        plane, best, normalize_bounds(plane, s.norm_percentiles), um, s, segment, getattr(segment, "prompt", None))
    return dict(tile=row, cells=cells, gray=gray, kept_labels=kept_l, rejected_labels=rej_l,
                window_labels=all_l,
                overlay=overlay_rgb(gray, kept_l, rej_l, max_px=4000), um_per_px=um, segment=segment)


# ---------------------------------------------------------------- comparing with the Fiji counts
def compare_with_fiji(output, fiji_output) -> list[dict]:
    """Join micro-SAM image counts with the Simple RGC counts (`auto_counts.csv`) and, where they
    exist, the reviewed counts (`manual_counts.csv`) of the Fiji pipeline, by retina and image."""
    ms = tiling.read_csv_rows(Path(output) / "counts" / "image_counts.csv")
    fiji = Path(fiji_output) / "counts"
    auto = {(r["sample"], r["image"]): r for r in tiling.read_csv_rows(fiji / "auto_counts.csv")}
    manual = {(r["sample"], r["image"]): r for r in tiling.read_csv_rows(fiji / "manual_counts.csv")}
    out = []
    for r in ms:
        k = (r["sample"], r["image"])
        a, m = auto.get(k, {}), manual.get(k, {})
        out.append(dict(sample=k[0], image=k[1], microsam=tiling._as_int(r["cells"]),
                        simple_rgc=tiling._as_int(a["auto_count"]) if a else None,
                        reviewed=tiling._as_int(m["final_count"]) if m else None))
    return out


# ---------------------------------------------------------------- command line
def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("survey", "run"):
        q = sub.add_parser(name)
        q.add_argument("--data", default="data")
        q.add_argument("--output", default="output/microsam")
        q.add_argument("--animals", nargs="*", help="only these animal numbers")
        for f in ("model", "engine", "checkpoint", "device"):
            q.add_argument(f"--{f}", default=getattr(Settings, f))
        for f in ("channel", "tile_px", "margin_px", "downsample"):
            q.add_argument(f"--{f.replace('_', '-')}", dest=f, type=int, default=getattr(Settings, f))
        for f in ("min_diameter_um", "max_diameter_um", "min_contrast", "default_um_per_px"):
            q.add_argument(f"--{f.replace('_', '-')}", dest=f, type=float, default=getattr(Settings, f))
        q.add_argument("--sampling", choices=SAMPLINGS, default=Settings.sampling,
                       help="grid = whole retina; fields = 3 fields per petal (clover.py)")
        q.add_argument("--field-um", dest="field_um", type=float, default=Settings.field_um)
        q.add_argument("--fields-per-petal", dest="fields_per_petal", type=int,
                       default=Settings.fields_per_petal)
        q.add_argument("--layout", default=None, help="CSV of hand-placed clover centres / petal angles")
        q.add_argument("--no-refine", action="store_true", help="keep micro-SAM's first outlines")
        q.add_argument("--labels-from", default=None, help="refine this finished run instead of segmenting")
        q.add_argument("--overwrite", action="store_true")
        q.add_argument("--limit-tiles", type=int, default=None)
    a = p.parse_args(argv)
    s = Settings(**{k: getattr(a, k) for k in ("model", "engine", "checkpoint", "device", "channel",
                                               "tile_px", "margin_px", "downsample", "min_diameter_um",
                                               "min_contrast",
                                               "max_diameter_um", "default_um_per_px", "sampling",
                                               "field_um", "fields_per_petal", "layout")},
                 refine=not a.no_refine)
    if a.cmd == "survey":
        rows = survey(a.data, s, a.animals)
        for r in rows:
            print(f"{r['sample']:>12} {r['image']:<30} {r.get('width_px', '?')}x{r.get('height_px', '?')} "
                  f"tiles={r.get('tiles', 0)} um/px={r.get('um_per_px') or '-'} {r['problem']}")
    else:
        rows = run(a.data, a.output, s, a.animals, a.overwrite, limit_tiles=a.limit_tiles,
                   labels_from=a.labels_from)
        print(f"{len(rows)} images complete, {sum(r['cells'] for r in rows)} cells")


if __name__ == "__main__":
    main()
