"""Automatic correction of doubtful micro-SAM outlines. Used by `microsam_batch.py` and the reviewer.

The batch engine ("ais") first marks every cell-like pixel and then floods that map from one seed per
cell. Where cells are sparse the map spills into background (ragged outlines), and two touching cells
with one seed become one outline. Asking the model for ONE cell, with a click on it, on a patch centred on
it, does not have these problems but is slower. So only doubtful outlines are asked for again:

- *dented* (solidity < 0.945: area / area of the convex hull) or larger than the size limit;
- a dented one is tried as two cells first, each click telling the model that the other is not the cell;
- a new outline is accepted only if it is cell-sized, smooth, and covers the bright part of the old one.

What fails stays as it was and is flagged for a person. Needs scipy and scikit-image; the model is passed
in as `prompt(points, is_cell) -> mask`, so the tests need no GPU."""
from __future__ import annotations

import inspect
import math
from typing import Callable

import numpy as np

SMOOTH = 0.945           # solidity below this = dented. In 40 outlines read by eye it held most merged pairs, no single cell
ACCEPT = 0.93            # solidity a new outline must reach
COVER = 0.8              # share of the old outline's bright pixels the new one(s) must cover
NOT_A_CELL = 0.85        # failed AND below this: 1 of 26 held an Imaris spot, the rest were vessel and speckle
MAX_CELL_UM = 42.0       # largest single RGC accepted; the batch size limit (30 um) is for unchecked outlines
PATCH_PX = 640           # what the model sees around a click; it rescales every input to 1024 px


def _call(fn, **kw):
    """Call `fn` with the keyword arguments it accepts (micro-SAM's signatures change by version)."""
    params = inspect.signature(fn).parameters
    if any(p.kind == p.VAR_KEYWORD for p in params.values()):
        return fn(**kw)
    return fn(**{k: v for k, v in kw.items() if k in params})


class ClickSegmenter:
    """micro-SAM's click-to-segment on a patch centred on the cell. The plugin's own tiled mode cuts
    an object at the border of its tile, which would give a wrong area; a centred patch cannot."""

    def __init__(self, model: str, checkpoint=None, device=None):
        import models
        self.args = dict(model_type=model, checkpoint_path=models.resolve(checkpoint), device=device)
        self.predictor = None
        self.image = self.corner = None                  # the patch the predictor holds now

    def __call__(self, image: np.ndarray, points: np.ndarray, is_cell: np.ndarray) -> np.ndarray:
        from micro_sam.v2.prompt_based_segmentation import promptable_segmentation_2d
        from micro_sam.v2.util import get_sam2_image_predictor, get_sam2_model
        if self.predictor is None:
            self.predictor = get_sam2_image_predictor(_call(get_sam2_model, **self.args))
        points, shape = np.asarray(points, float), np.array(image.shape)
        size = np.minimum(PATCH_PX, shape)
        # a new patch takes about 2 s without a GPU, so stay in this one while the cell is well inside
        stay = self.image is image and all(
            (a == 0 or p >= a + n * 0.25) and (a + n == full or p <= a + n * 0.75)
            for a, p, n, full in zip(self.corner, points[0], size, shape))
        corner = self.corner if stay else np.clip(points[0] - size // 2, 0, shape - size).astype(int)
        y0, x0 = corner
        local = points - corner
        inside = np.all((local >= 0) & (local < size), axis=1)
        local, lab = local[inside], np.asarray(is_cell)[inside]
        if not stay:
            self.image = None                            # in case the next line fails
            promptable_segmentation_2d(self.predictor, image=image[y0:y0 + size[0], x0:x0 + size[1]],
                                       points=local[:1], labels=lab[:1])
            self.image, self.corner = image, corner
        masks, _, _ = self.predictor.predict(point_coords=local[:, ::-1].copy(), point_labels=lab,
                                             multimask_output=False)
        out = np.zeros(image.shape, bool)
        out[y0:y0 + size[0], x0:x0 + size[1]] = np.asarray(masks).squeeze() > 0
        return out


def solidity(mask: np.ndarray) -> float:
    from skimage.measure import regionprops
    return float(regionprops(mask.astype(np.uint8))[0].solidity) if mask.any() else 0.0


def _bright(image, mask):
    """The object's pixels brighter than half way between the background around it and the cell."""
    from scipy import ndimage as ndi
    s = ndi.gaussian_filter(image.astype(np.float32), 1.0)
    ring = ndi.binary_dilation(mask, iterations=8) & ~mask
    lo = float(np.percentile(s[ring], 20)) if ring.any() else 0.0
    return mask & (s > lo + 0.5 * (float(np.percentile(s[mask], 95)) - lo))


def _two_seeds(bright):
    """A point in each half of a two-lobed shape (2-means, then the thickest place near each mean)."""
    from scipy import ndimage as ndi
    p = np.argwhere(bright).astype(float)
    axis = np.linalg.svd(p - p.mean(0), full_matrices=False)[2][0]
    side = (p - p.mean(0)) @ axis >= 0
    for _ in range(20):
        if side.all() or not side.any():
            return None
        c = np.array([p[~side].mean(0), p[side].mean(0)])
        side = ((p - c[1]) ** 2).sum(1) < ((p - c[0]) ** 2).sum(1)
    d, (yy, xx) = ndi.distance_transform_edt(bright), np.indices(bright.shape)
    near = [d * (np.hypot(yy - y, xx - x) < 5) for y, x in c]
    return None if min(n.max() for n in near) <= 0 else np.array(
        [np.unravel_index(int(n.argmax()), n.shape) for n in near], float)


def refine(image: np.ndarray, labels: np.ndarray, which, um_per_px: float, prompt: Callable,
           min_um: float = 8.0, max_um: float = 30.0) -> tuple[np.ndarray, dict[int, str], dict[int, str]]:
    """Ask again for the doubtful outlines among the labels `which`.

    Returns (labels, outline, check): `outline` {label: "redrawn" | "split" | "large"} for the objects
    this step vouches for ("large" = one big smooth filled cell, unchanged), and `check`
    {label: reason} for those it could not settle; "not a cell" when nothing about it is cell-like."""
    from scipy import ndimage as ndi
    from skimage.measure import regionprops
    out, outline, check = labels.copy(), {}, {}
    which, new = set(int(i) for i in which), int(labels.max(initial=0)) + 1

    def px(um):
        return math.pi * (um / 2 / um_per_px) ** 2

    def good(m):
        return m is not None and px(min_um) <= m.sum() <= px(MAX_CELL_UM) and solidity(m) >= ACCEPT

    pad = int(70 / um_per_px)
    props = [p for p in regionprops(labels.astype(np.int32)) if p.label in which]
    for p in sorted(props, key=lambda p: (p.centroid[0] // 256, p.centroid[1] // 256)):   # few new patches
        big = p.area > px(max_um)
        if not big and p.solidity >= SMOOTH:
            continue
        y0, x0 = max(0, p.bbox[0] - pad), max(0, p.bbox[1] - pad)
        sl = (slice(y0, p.bbox[2] + pad), slice(x0, p.bbox[3] + pad))
        me, sub = labels[sl] == p.label, out[sl]
        bright = _bright(image[sl], me)
        if big and p.solidity >= SMOOTH and p.area <= px(MAX_CELL_UM) and bright.sum() >= 0.5 * p.area:
            outline[p.label] = "large"
            continue

        def ask(pts, is_cell):
            m = prompt(np.asarray(pts, float) + [y0, x0], np.array(is_cell))
            at = tuple(np.round(pts[0]).astype(int))
            if m is None or not m[sl][at]:
                return None
            comp, _ = ndi.label(m[sl])
            return ndi.binary_fill_holes(comp == comp[at])

        pieces = None
        seeds = _two_seeds(bright) if bright.sum() > 2 * px(min_um) and solidity(bright) < SMOOTH else None
        if seeds is not None:
            a, b = ask(seeds, [1, 0]), ask(seeds[::-1], [1, 0])
            if good(a) and good(b):
                small, large = sorted((int(a.sum()), int(b.sum())))
                if ((a & b).sum() < 0.1 * small and small >= 0.25 * large
                        and (bright & (a | b)).sum() >= COVER * bright.sum()):
                    pieces = [a, b & ~a]
        if pieces is None and bright.any():
            d = ndi.distance_transform_edt(bright)
            a = ask(np.array([np.unravel_index(int(d.argmax()), d.shape)], float), [1])
            if good(a) and (bright & a).sum() >= COVER * bright.sum():
                rest, n = ndi.label(bright & ~a)
                if not n or np.bincount(rest.ravel())[1:].max() < px(min_um):    # no second cell left out
                    pieces = [a]
        if pieces is None:
            check[p.label] = "not a cell" if p.solidity < NOT_A_CELL else "large" if big else "dented"
            continue
        sub[me] = 0
        for k, m in enumerate(pieces):
            lid = p.label if k == 0 else new
            new += k > 0
            sub[m & (sub == 0)] = lid                    # never takes pixels from another cell
            outline[lid] = "split" if len(pieces) > 1 else "redrawn"
    return out, outline, check
