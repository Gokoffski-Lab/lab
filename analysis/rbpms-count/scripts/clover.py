"""Sampling fields on a whole retina flat-mount ("clover"): 3 per petal, centre to edge.

A rat retina is flat-mounted as a clover of 4 petals around the optic nerve head (ONH). The lab's
20x counts sampled 12 fields per retina, 3 along each petal (central, mid, peripheral), each
0.146 mm². This module places the same fields on a stitched image of the whole clover, so a
stitched retina can be counted and reviewed on 12 small fields first and in full later.

1. **Tissue.** A smoothed, shrunk copy of the image is split into tissue and background with
   Otsu's threshold; the largest piece is the retina.
2. **Centre.** The ONH is taken as the centre of mass of the tissue (the petals balance around it).
3. **Petals.** The radial cuts show up as directions from the centre with little tissue. The 4
   deepest gaps, at least 40 degrees apart, are the cuts; each petal's axis is half way between
   two cuts. When the cuts are not clear (the gaps are shallow) the petals are put 90 degrees
   apart where the tissue reaches furthest, and the layout is marked `sectors`.
4. **Fields.** Along each petal axis the distance from the centre to the tissue edge is split into
   3 equal bands; a field sits in the middle of each band (1 = central, 2 = mid, 3 = peripheral),
   and at least one field width from the centre so the 4 central fields never overlap. A field
   less than `min_tissue` covered by tissue (a tear, the edge) slides along the axis, its centre
   staying in its own band, to the nearest well covered spot that overlaps no other field.

Petals are lettered a-d clockwise, starting with the one nearest 12 o'clock in the image. Angles
are compass angles in degrees: 0 = up, 90 = right.

In a stitched scan, the padding around the scanned area is exactly the black level and is never
tissue; inside the scan, tissue is what is brighter than the lower of 3-level Otsu thresholds on log
intensity (slide / dim tissue / bright tissue), so a dimly stained third still counts as tissue. Without padding, the tissue is what is
brighter than Otsu's threshold after smoothing.

Every layout can be checked on the overview picture the batch writes, and replaced by hand: list
`sample, image, centre_x, centre_y, petal_angles, petal_tips` in a CSV and pass it as the layout
file (or mark them on the image with `mark_clover.py`). `onh_radius_um` makes the optic nerve
head a disc: the petals then run from its rim, and no field reaches into it. `petal_tips`
("x,y;x,y;..." in pixels) is the surest: the fields then run from the centre
to each tip, whatever the tissue outline. Otherwise `petal_angles` (degrees separated by `;`)
sets the directions and the tissue sets how far each petal reaches; a row with only the centre
keeps the automatic petals around that centre.

numpy + scipy only, so it runs without a GPU and in the tests.
"""
from __future__ import annotations

import math
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

import numpy as np

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import tiling  # noqa: E402

FIELD_AREA_MM2 = 0.1457               # one 20x field of the lab's earlier counts (1936 x 1460 px)
FIELD_UM = round(math.sqrt(FIELD_AREA_MM2) * 1000)      # the same area as a square: 382 um
PETALS = "abcd"
REGIONS = {3: ("central", "mid", "peripheral")}

LAYOUT_COLUMNS = ["sample", "image", "centre_x", "centre_y", "onh_radius_um", "petal_angles",
                  "petal_tips", "cut_angles",
                  "petal_radius_um", "method", "shrink", "note"]
FIELD_COLUMNS = ["sample", "image", "field", "tile", "petal", "position", "region",
                 "centre_x", "centre_y", "x0", "y0", "x1", "y1", "distance_um", "petal_radius_um",
                 "angle_deg", "tissue_fraction", "moved_um", "method"]


@dataclass
class Layout:
    """Where the ONH and the petals are, in full-resolution pixels and compass degrees."""
    centre_x: float
    centre_y: float
    petal_angles: list[float]
    petal_radius_px: list[float] = field(default_factory=list)
    cut_angles: list[float] = field(default_factory=list)
    method: str = "auto"                  # auto (cuts found), sectors (fallback), manual
    note: str = ""
    onh_radius_px: float = 0.0            # the optic nerve head disc: fields stay outside it


# ---------------------------------------------------------------- small helpers
def _direction(angle_deg: float) -> tuple[float, float]:
    """(dx, dy) of a compass angle in image coordinates (y points down)."""
    a = math.radians(angle_deg)
    return math.sin(a), -math.cos(a)


def _circ_mid(a: float, b: float) -> float:
    """The angle half way from a to b, going clockwise."""
    return (a + ((b - a) % 360) / 2) % 360


def _circ_dist(a: float, b: float) -> float:
    d = abs(a - b) % 360
    return min(d, 360 - d)


def shrink(plane: np.ndarray, f: int) -> np.ndarray:
    """Mean of f x f blocks, as float32 (the plane can be uint16)."""
    if f <= 1:
        return plane.astype(np.float32)
    h, w = plane.shape
    ph, pw = (-h) % f, (-w) % f
    p = np.pad(plane, ((0, ph), (0, pw)), mode="edge").astype(np.float32)
    return p.reshape(p.shape[0] // f, f, p.shape[1] // f, f).mean(axis=(1, 3))


def shrink_factor(shape, max_px: int = 1024) -> int:
    return max(1, math.ceil(max(shape) / max_px))


def combine_channels(planes, max_px: int = 1024) -> tuple[np.ndarray, int]:
    """All channels of an image, shrunk and combined, for finding the tissue: each channel is
    scaled to its own 99.5th percentile, then the brightest channel wins at every pixel. The RBPMS
    channel alone follows where RGCs are dense and can miss dim parts of a retina; another
    channel (e.g. CTB or background autofluorescence) usually outlines the whole tissue.
    `planes` is an iterable of 2D arrays of one size (read one at a time to save memory)."""
    out, f = None, None
    for p in planes:
        f = f or shrink_factor(p.shape, max_px)
        sm = shrink(p, f)
        lo = float(sm.min())
        hi = float(np.percentile(sm[sm > lo], 99.5)) if (sm > lo).any() else lo + 1
        sm = (sm - lo) / max(hi - lo, 1e-6)
        out = sm if out is None else np.maximum(out, sm)
    if out is None:
        raise ValueError("no channels")
    return out.astype(np.float32), f


def otsu3_low(values: np.ndarray, bins: int = 64) -> float:
    """The lower of the two thresholds that split `values` into 3 classes best (multi-level Otsu).

    Inside a stitched scan there are 3 levels: slide, dimly stained tissue and brightly stained
    tissue. A 2-class split puts the dim tissue with the slide; the lower 3-class threshold keeps
    it as tissue. Without a dim part, the classes are slide and two levels of tissue, and the lower
    threshold still separates the slide."""
    hist, edges = np.histogram(values, bins=bins)
    mids = (edges[:-1] + edges[1:]) / 2
    w = np.cumsum(hist).astype(float)
    m = np.cumsum(hist * mids)
    tot_w, tot_m = w[-1], m[-1]
    best, arg = -1.0, 0
    for i in range(bins - 2):
        for j in range(i + 1, bins - 1):
            w0, w1, w2 = w[i], w[j] - w[i], tot_w - w[j]
            if min(w0, w1, w2) <= 0:
                continue
            m0, m1, m2 = m[i] / w0, (m[j] - m[i]) / w1, (tot_m - m[j]) / w2
            score = w0 * m0 ** 2 + w1 * m1 ** 2 + w2 * m2 ** 2
            if score > best:
                best, arg = score, i
    return float(edges[arg + 1])


def otsu(values: np.ndarray, bins: int = 256) -> float:
    hist, edges = np.histogram(values, bins=bins)
    mids = (edges[:-1] + edges[1:]) / 2
    w0 = np.cumsum(hist)
    w1 = w0[-1] - w0
    m0 = np.cumsum(hist * mids) / np.maximum(w0, 1)
    m1 = (np.sum(hist * mids) - np.cumsum(hist * mids)) / np.maximum(w1, 1)
    between = w0 * w1 * (m0 - m1) ** 2
    return float(mids[int(np.argmax(between[:-1]))])


# ---------------------------------------------------------------- 1. tissue
def tissue_mask(plane: np.ndarray, um_per_px: float, max_px: int = 1024,
                smooth_um: float = 40.0, close_um: float = 100.0, shrunk=None):
    """(mask, tissue, f, small), all shrunk by `f`: `mask` is the retina's outline with holes
    filled (for finding the centre and petals), `tissue` leaves tears and holes out (for how much
    of a field is tissue), `small` is the shrunk image. `shrunk` = (small, f) uses an image already
    shrunk, e.g. all channels combined by `combine_channels`."""
    from scipy import ndimage as ndi
    if shrunk is not None:
        small, f = shrunk
        black = float(small.min())
    else:
        h, w = plane.shape
        f = shrink_factor(plane.shape, max_px)
        small = shrink(plane, f)
        black = float(plane.min())
    um = um_per_px * f
    sm = ndi.gaussian_filter(small, max(1.0, smooth_um / um))
    vals = sm[small > black]
    if vals.size < 16:
        z = np.zeros(small.shape, bool)
        return z, z, f, small
    padding = small <= black + 1e-6 * max(1.0, float(small.max()) - black)
    if padding.mean() >= 0.02:
        # a stitched scan: the padding (exactly the black level) is never tissue. Inside the scan,
        # tissue is split from the slide at the lower 3-level Otsu threshold of log intensity, so
        # a dimly stained part of a retina stays tissue (a 2-level split puts it with the slide)
        scan = ndi.binary_erosion(~padding, iterations=1)
        lg = np.log1p(np.maximum(sm - black, 0))
        inside = lg[scan]
        raw = scan & (lg > otsu3_low(inside)) if inside.size >= 16 else scan
        raw = ndi.binary_opening(raw, iterations=1)
    else:
        raw = sm > otsu(vals)
    mask = raw
    r = max(1, int(round(close_um / um)))
    yy, xx = np.mgrid[-r:r + 1, -r:r + 1]
    disk = xx ** 2 + yy ** 2 <= r * r
    mask = ndi.binary_closing(np.pad(mask, r), structure=disk)[r:-r, r:-r]
    mask = ndi.binary_fill_holes(mask)
    lab, n = ndi.label(mask)
    if n > 1:
        sizes = ndi.sum(mask, lab, index=np.arange(1, n + 1))
        mask = lab == (1 + int(np.argmax(sizes)))
    return mask, raw & mask, f, small


# ---------------------------------------------------------------- 2-3. centre and petals
def _ray_profile(mask: np.ndarray, cx: float, cy: float, angles: np.ndarray, r_max: float):
    """For each angle: the samples along the ray (n_angles x n_steps booleans) and step radii."""
    radii = np.arange(0, r_max, 0.5)
    dx = np.sin(np.radians(angles))[:, None]
    dy = -np.cos(np.radians(angles))[:, None]
    xs = np.round(cx + dx * radii[None, :]).astype(int)
    ys = np.round(cy + dy * radii[None, :]).astype(int)
    inside = (xs >= 0) & (xs < mask.shape[1]) & (ys >= 0) & (ys < mask.shape[0])
    hit = np.zeros(xs.shape, bool)
    hit[inside] = mask[ys[inside], xs[inside]]
    return hit, radii


def _extent(hit: np.ndarray, radii: np.ndarray) -> np.ndarray:
    """Distance to the furthest tissue along each ray."""
    last = np.where(hit.any(axis=1), hit.shape[1] - 1 - np.argmax(hit[:, ::-1], axis=1), 0)
    return radii[last]


def find_layout(mask: np.ndarray, centre: tuple[float, float] | None = None,
                n_petals: int = 4, min_gap_deg: float = 40.0, min_depth: float = 0.2) -> Layout:
    """Centre and petal axes of a clover, in the pixels of `mask` (see `tissue_mask`)."""
    from scipy import ndimage as ndi
    if not mask.any():
        raise ValueError("no tissue found")
    if centre is None:
        cy, cx = ndi.center_of_mass(mask)
    else:
        cx, cy = centre
    angles = np.arange(360.0)
    r_max = math.hypot(*mask.shape)
    hit, radii = _ray_profile(mask, cx, cy, angles, r_max)
    ext = _extent(hit, radii)
    rm = float(np.median(ext))
    band = (radii >= 0.3 * rm) & (radii <= 0.85 * rm)
    cover = hit[:, band].mean(axis=1) if band.any() else np.ones(360)
    k = 7                                                    # circular smoothing, degrees
    cover_s = np.convolve(np.concatenate([cover[-k:], cover, cover[:k]]), np.ones(2 * k + 1) / (2 * k + 1),
                          mode="same")[k:-k]
    base = float(np.median(cover_s))
    cuts, left = [], cover_s.copy()
    for _ in range(n_petals):
        a = int(np.argmin(left))
        cuts.append(float(a))
        for d in range(-int(min_gap_deg), int(min_gap_deg) + 1):
            left[(a + d) % 360] = np.inf
    depth = min(base - cover_s[int(c)] for c in cuts)
    if depth >= min_depth:
        cuts.sort()
        axes = [_circ_mid(cuts[i], cuts[(i + 1) % n_petals]) for i in range(n_petals)]
        method = "auto"
    else:                                   # no clear cuts: petals 90 degrees apart, furthest reach
        step = 360 / n_petals
        offs = np.arange(0, step, 1.0)
        score = [sum(ext[int(round(o + j * step)) % 360] for j in range(n_petals)) for o in offs]
        o = float(offs[int(np.argmax(score))])
        axes = [(o + j * step) % 360 for j in range(n_petals)]
        cuts = [(a + step / 2) % 360 for a in axes]
        method = "sectors"
    lay = Layout(centre_x=float(cx), centre_y=float(cy), petal_angles=axes, cut_angles=cuts,
                 method=method, note=f"cut depth {depth:.2f}")
    lay.petal_angles, lay.petal_radius_px = _order_and_reach(mask, lay)
    return lay


def _order_and_reach(mask: np.ndarray, lay: Layout, spread_deg: float = 10.0):
    """Petals lettered clockwise from the one nearest 12 o'clock, and how far each reaches
    (median furthest tissue over +-`spread_deg` around its axis)."""
    first = min(range(len(lay.petal_angles)), key=lambda i: _circ_dist(lay.petal_angles[i], 0))
    axes = sorted(lay.petal_angles, key=lambda a: (a - lay.petal_angles[first]) % 360)
    r_max = math.hypot(*mask.shape)
    reach = []
    for a in axes:
        around = np.arange(a - spread_deg, a + spread_deg + 1, 1.0) % 360
        hit, radii = _ray_profile(mask, lay.centre_x, lay.centre_y, around, r_max)
        reach.append(float(np.median(_extent(hit, radii))))
    return axes, reach


# ---------------------------------------------------------------- 4. fields
def _box(cx: float, cy: float, side: float, w: int, h: int) -> tuple[int, int, int, int]:
    """A side x side box centred on (cx, cy), pushed inside a w x h image."""
    s = int(round(side))
    x0 = int(round(cx - s / 2))
    y0 = int(round(cy - s / 2))
    x0 = min(max(0, x0), max(0, w - s))
    y0 = min(max(0, y0), max(0, h - s))
    return x0, y0, min(w, x0 + s), min(h, y0 + s)


def _overlap(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _coverage(mask: np.ndarray, f: int, box) -> float:
    x0, y0, x1, y1 = (int(v // f) for v in box)
    x1, y1 = max(x1, x0 + 1), max(y1, y0 + 1)
    sub = mask[y0:y1, x0:x1]
    return float(sub.mean()) if sub.size else 0.0


def place_fields(mask: np.ndarray, f: int, lay: Layout, width: int, height: int, field_px: float,
                 per_petal: int = 3, min_tissue: float = 0.9) -> list[dict]:
    """`per_petal` fields along each petal axis. `lay` is in full-resolution pixels, `mask` is
    the tissue (tears left out) shrunk by `f`."""
    regions = REGIONS.get(per_petal, tuple(str(k) for k in range(1, per_petal + 1)))
    out = []
    for i, (angle, reach) in enumerate(zip(lay.petal_angles, lay.petal_radius_px)):
        dx, dy = _direction(angle)
        # the petal runs from the rim of the ONH (when its radius is given) to the tip
        rim = lay.onh_radius_px
        band = max(reach - rim, 0.0) / per_petal
        for k in range(1, per_petal + 1):
            # fields of neighbouring petals must not overlap near the ONH: square fields 90 degrees
            # apart can only touch when their centres are less than one field width out. And no
            # corner of a field may reach into the ONH disc.
            d_min = max(field_px, rim + field_px / math.sqrt(2)) if rim else field_px
            d0 = max(rim + (k - 0.5) * band, d_min)
            # a field on a tear or past the edge slides along the axis, its centre staying in
            # its own third of the petal, and never onto a field already placed
            lo, hi = max(rim + (k - 1) * band, d_min), rim + k * band
            steps = [d0]
            step = max(field_px / 8, 1.0)
            for j in range(1, 1 + int(band // step)):
                steps += [d for d in (d0 - j * step, d0 + j * step) if lo <= d <= hi]
            best = None
            for d in steps:
                box = _box(lay.centre_x + dx * d, lay.centre_y + dy * d, field_px, width, height)
                if any(_overlap(box, (o["x0"], o["y0"], o["x1"], o["y1"])) for o in out):
                    continue
                cov = _coverage(mask, f, box)
                if best is None or cov > best[0] + 1e-9:
                    best = (cov, d, box)
                if cov >= min_tissue:
                    best = (cov, d, box)
                    break
            if best is None:                    # nowhere free: keep the middle of the band
                box = _box(lay.centre_x + dx * d0, lay.centre_y + dy * d0, field_px, width, height)
                best = (_coverage(mask, f, box), d0, box)
            cov, d, box = best
            out.append(dict(petal=PETALS[i] if i < len(PETALS) else str(i + 1), position=k,
                            region=regions[k - 1], angle_deg=round(angle, 1),
                            distance_px=d, moved_px=d - d0, petal_radius_px=reach,
                            x0=box[0], y0=box[1], x1=box[2], y1=box[3],
                            centre_x=(box[0] + box[2]) / 2, centre_y=(box[1] + box[3]) / 2,
                            tissue_fraction=round(cov, 3)))
    return out


def field_name(image: str, petal: str, position: int) -> str:
    return f"{image}_{petal}{position}"


def field_tiles(sample: str, image: str, fields: Sequence[dict], width: int, height: int,
                margin_px: int) -> list[tiling.Tile]:
    """Each field as a `tiling.Tile`: the field is the core (the counting area), padded by the
    margin so micro-SAM sees whole cells on its border."""
    out = []
    for r in fields:
        cx0, cy0, cx1, cy1 = (tiling._as_int(r[k]) for k in ("x0", "y0", "x1", "y1"))
        x0, y0 = max(0, cx0 - margin_px), max(0, cy0 - margin_px)
        x1, y1 = min(width, cx1 + margin_px), min(height, cy1 + margin_px)
        out.append(tiling.Tile(sample=sample, image=image,
                               tile=r.get("tile") or field_name(image, r["petal"], int(r["position"])),
                               col=int(r["position"]), row=PETALS.find(str(r["petal"])),
                               x0=x0, y0=y0, w=x1 - x0, h=y1 - y0, core_x0=cx0, core_y0=cy0,
                               core_x1=cx1, core_y1=cy1, margin=margin_px,
                               is_right=cx1 == width, is_bottom=cy1 == height))
    return out


# ---------------------------------------------------------------- the whole step
def read_overrides(path) -> dict[tuple[str, str], dict]:
    """Hand-made layouts: {(sample, image): row}. Missing file or None -> {}."""
    if not path:
        return {}
    return {(r["sample"], r["image"]): r for r in tiling.read_csv_rows(path)
            if r.get("sample") and r.get("image")}


def _points(text) -> list[tuple[float, float]]:
    """"x,y;x,y;..." -> [(x, y), ...]"""
    out = []
    for p in str(text or "").split(";"):
        xy = [v for v in p.replace(" ", ",").split(",") if v.strip()]
        if len(xy) == 2:
            out.append((float(xy[0]), float(xy[1])))
    return out


def _compass(dx: float, dy: float) -> float:
    return math.degrees(math.atan2(dx, -dy)) % 360


def _angles(text) -> list[float]:
    return [float(a) for a in str(text or "").replace(",", ";").split(";") if a.strip()]


def plan_fields(plane: np.ndarray, um_per_px: float, sample: str, image: str,
                field_um: float = FIELD_UM, per_petal: int = 3, min_tissue: float = 0.9,
                override: dict | None = None, shrunk=None) -> tuple[dict, list[dict], dict]:
    """Find the clover and place the fields on one image.

    Returns (layout_row, field_rows, picture) where the rows are ready for `clover_layout.csv`
    and `fields.csv`, and `picture` holds what `save_overview` draws. `shrunk` = (small, f) from
    `combine_channels` finds the tissue on all channels instead of `plane` alone."""
    h, w = plane.shape
    mask, tissue, f, small = tissue_mask(plane, um_per_px, shrunk=shrunk)
    centre = None
    if override and str(override.get("centre_x", "")).strip() and str(override.get("centre_y", "")).strip():
        centre = (float(override["centre_x"]) / f, float(override["centre_y"]) / f)
    lay = find_layout(mask, centre)
    manual = _angles(override.get("petal_angles")) if override else []
    if manual:
        lay.petal_angles, lay.cut_angles = manual, []
        lay.petal_angles, lay.petal_radius_px = _order_and_reach(mask, lay)
    if override:
        lay.method = "manual" if manual else f"{lay.method}+centre"
    # to full resolution
    lay.centre_x, lay.centre_y = lay.centre_x * f + f / 2, lay.centre_y * f + f / 2
    if centre is not None:                       # keep a hand-placed centre exactly as given
        lay.centre_x, lay.centre_y = float(override["centre_x"]), float(override["centre_y"])
    lay.petal_radius_px = [r * f for r in lay.petal_radius_px]
    onh_um = tiling._as_float((override or {}).get("onh_radius_um"), 0.0) or 0.0
    lay.onh_radius_px = onh_um / um_per_px
    tips = _points(override.get("petal_tips")) if override else []
    if tips:                    # hand-placed petal tips: fields run from the centre to each tip
        pet = [(_compass(x - lay.centre_x, y - lay.centre_y), math.hypot(x - lay.centre_x, y - lay.centre_y))
               for x, y in tips]
        first = min(range(len(pet)), key=lambda i: _circ_dist(pet[i][0], 0))
        a0 = pet[first][0]
        pet.sort(key=lambda a: (a[0] - a0) % 360)
        lay.petal_angles = [a for a, _ in pet]
        lay.petal_radius_px = [r for _, r in pet]
        lay.cut_angles, lay.method = [], "manual"
    fields = place_fields(tissue, f, lay, w, h, field_um / um_per_px, per_petal, min_tissue)
    rows = []
    for r in fields:
        rows.append(dict(sample=sample, image=image, field=f"{r['petal']}{r['position']}",
                         tile=field_name(image, r["petal"], r["position"]), petal=r["petal"],
                         position=r["position"], region=r["region"],
                         centre_x=round(r["centre_x"], 1), centre_y=round(r["centre_y"], 1),
                         x0=r["x0"], y0=r["y0"], x1=r["x1"], y1=r["y1"],
                         distance_um=round(r["distance_px"] * um_per_px, 1),
                         petal_radius_um=round(r["petal_radius_px"] * um_per_px, 1),
                         angle_deg=r["angle_deg"], tissue_fraction=r["tissue_fraction"],
                         moved_um=round(r["moved_px"] * um_per_px, 1), method=lay.method))
    layout_row = dict(sample=sample, image=image, centre_x=round(lay.centre_x, 1),
                      centre_y=round(lay.centre_y, 1), onh_radius_um=onh_um or "",
                      petal_angles=";".join(f"{a:.1f}" for a in lay.petal_angles),
                      petal_tips=(override or {}).get("petal_tips", "") if tips else "",
                      cut_angles=";".join(f"{a:.1f}" for a in lay.cut_angles),
                      petal_radius_um=";".join(f"{r * um_per_px:.0f}" for r in lay.petal_radius_px),
                      method=lay.method, shrink=f, note=lay.note)
    return layout_row, rows, dict(small=small, mask=mask, f=f, layout=lay)


def save_overview(path, picture: dict, fields: Sequence[dict], title: str = "") -> Path:
    """A picture of the whole clover with the tissue outline, centre, petal axes and fields."""
    from matplotlib.figure import Figure
    small, mask, f, lay = picture["small"], picture["mask"], picture["f"], picture["layout"]
    lo, hi = np.percentile(small[mask] if mask.any() else small, (1, 99.5))
    img = np.clip((small - lo) / max(hi - lo, 1e-6), 0, 1)
    fig = Figure(figsize=(8, 8 * small.shape[0] / small.shape[1] + 0.4), dpi=120)
    ax = fig.add_axes([0, 0, 1, 0.95])
    ax.imshow(img, cmap="gray", interpolation="nearest")
    ax.contour(mask, levels=[0.5], colors=["#4fd0e6"], linewidths=0.8)
    cx, cy = lay.centre_x / f, lay.centre_y / f
    ax.plot([cx], [cy], "+", color="#ff4fd0", ms=14, mew=2)
    if lay.onh_radius_px:
        from matplotlib.patches import Circle
        ax.add_patch(Circle((cx, cy), lay.onh_radius_px / f, fill=False, edgecolor="#ff4fd0", lw=1.2))
    for a, r in zip(lay.petal_angles, lay.petal_radius_px):
        dx, dy = _direction(a)
        ax.plot([cx, cx + dx * r / f], [cy, cy + dy * r / f], color="#ff4fd0", lw=0.8, ls="--")
    for a in lay.cut_angles:
        dx, dy = _direction(a)
        rr = max(lay.petal_radius_px or [1]) / f
        ax.plot([cx, cx + dx * rr], [cy, cy + dy * rr], color="#e8c46a", lw=0.6, ls=":")
    for r in fields:
        x0, y0, x1, y1 = (tiling._as_int(r[k]) / f for k in ("x0", "y0", "x1", "y1"))
        ok = tiling._as_float(r.get("tissue_fraction"), 1.0) >= 0.9
        ax.add_patch(_rect(x0, y0, x1 - x0, y1 - y0, "#ffd400" if ok else "#ff7a00"))
        ax.text(x1 + 2, y0, r["field"], color="#ffd400" if ok else "#ff7a00", fontsize=9,
                va="top", ha="left")
    ax.set_axis_off()
    fig.suptitle(f"{title}   layout: {lay.method}", fontsize=10)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, facecolor="black")
    return path


def _rect(x, y, w, h, colour):
    from matplotlib.patches import Rectangle
    return Rectangle((x, y), w, h, fill=False, edgecolor=colour, linewidth=1.2)
