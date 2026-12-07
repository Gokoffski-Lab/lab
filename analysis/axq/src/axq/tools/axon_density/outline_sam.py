"""Optional nerve outline from micro-SAM, prompted by the classical centerline.

Otsu on the log mean projection finds everything brighter than empty background, so tissue or a second
nerve that touches the nerve joins its outline. `straighten.refine_centerline` already re-centres the
centerline there; this module goes one step further and asks Segment Anything (micro-SAM,
https://github.com/computational-cell-analytics/micro-sam) for the nerve's own outline:

1. The nerve is cut into overlapping pieces along the refined centerline.
2. Each piece is one prompt: a box around that stretch of nerve, positive points on the centerline,
   and negative points on outline pixels that `refine_centerline` judged not to be nerve.
3. The pieces' masks are joined, and the largest component that holds the centerline is the outline.

The image is encoded once, at most `max_side` pixels on its longer side. No training is needed. micro-SAM
(and PyTorch) are imported only when this runs, so axq works without them.
"""

from __future__ import annotations

from typing import Callable

import numpy as np
from scipy import ndimage as ndi

# (image2d float, prompts) -> list of boolean masks, one per prompt. Prompts are dicts with
# "box" (y0, x0, y1, x1) and "points" (n, 2) as (y, x) with "labels" (n,) 1 = nerve, 0 = not nerve.
Segmenter = Callable[[np.ndarray, list[dict]], list[np.ndarray]]

_MODELS: dict[str, object] = {}


def microsam_segmenter(model_type: str = "hvit_t", device: str | None = None) -> Segmenter:
    """Segmenter backed by micro-SAM 2 (`micro_sam.v2`). The predictor is kept between calls."""

    def run(image: np.ndarray, prompts: list[dict]) -> list[np.ndarray]:
        from micro_sam.v2.prompt_based_segmentation import promptable_segmentation_2d
        from micro_sam.v2.util import get_sam2_image_predictor, get_sam2_model

        key = f"{model_type}:{device}"
        if key not in _MODELS:
            _MODELS[key] = get_sam2_image_predictor(get_sam2_model(model_type=model_type, device=device))
        predictor = _MODELS[key]
        promptable_segmentation_2d(predictor, image=image)  # encode once
        out = []
        for pr in prompts:
            m = promptable_segmentation_2d(
                predictor,
                points=pr["points"].astype(float),
                labels=pr["labels"].astype(int),
                boxes=np.asarray([pr["box"]], float),
            )
            out.append(np.zeros(image.shape, bool) if m is None else np.asarray(m) > 0)
        return out

    return run


def prompts_along(
    mask: np.ndarray,
    pts: np.ndarray,
    normals: np.ndarray,
    up: np.ndarray,
    down: np.ndarray,
    piece_px: float,
    n_neg: int = 4,
) -> tuple[list[dict], np.ndarray]:
    """One prompt per overlapping piece of nerve, and the clean tube the prompts were built from."""
    h, w = mask.shape
    tube = tube_mask(mask.shape, pts, normals, up, down)
    not_nerve = mask & ~ndi.binary_dilation(tube, iterations=max(2, int(0.1 * np.median(up + down))))
    nn_dist = ndi.distance_transform_edt(not_nerve)
    step = max(1, int(piece_px / 2))
    end = min(int(np.median(up + down) / 2), len(pts) // 2)
    prompts = []
    for a in range(0, max(1, len(pts) - step), step):
        b = min(len(pts), a + int(piece_px))
        seg = slice(a, b)
        corners = np.concatenate(
            [pts[seg] - up[seg, None] * normals[seg], pts[seg] + down[seg, None] * normals[seg]]
        )
        pad = 0.15 * float(np.median(up[seg] + down[seg]))
        x0, y0 = np.clip(corners.min(0) - pad, 0, None)
        x1, y1 = corners.max(0) + pad
        x1, y1 = min(x1, w - 1), min(y1, h - 1)
        k = np.linspace(a, b - 1, 3).round().astype(int)
        k = np.clip(k, end, len(pts) - 1 - end)  # not on the blunt nerve ends
        pos = pts[k][:, ::-1]  # (y, x)
        box_sl = (slice(int(y0), int(y1) + 1), slice(int(x0), int(x1) + 1))
        neg = _spread_maxima(nn_dist[box_sl], n_neg) + [int(y0), int(x0)]
        points = np.vstack([pos, neg]) if len(neg) else pos
        labels = np.concatenate([np.ones(len(pos), int), np.zeros(len(neg), int)])
        prompts.append({"box": (y0, x0, y1, x1), "points": points, "labels": labels})
    return prompts, tube


def tube_mask(shape, pts, normals, up, down) -> np.ndarray:
    """Raw-image pixels between the clean upper and lower nerve edges."""
    out = np.zeros(shape, bool)
    for frac in np.linspace(-1, 1, 41):
        ext = np.where(frac < 0, up, down) * abs(frac)
        q = np.round(pts + (np.sign(frac) * ext)[:, None] * normals).astype(int)
        ok = (q[:, 0] >= 0) & (q[:, 0] < shape[1]) & (q[:, 1] >= 0) & (q[:, 1] < shape[0])
        out[q[ok, 1], q[ok, 0]] = True
    return ndi.binary_closing(out, iterations=2)


def _spread_maxima(dist: np.ndarray, n: int) -> np.ndarray:
    """Up to n interior points (y, x) of the non-nerve parts, far from each other."""
    if n <= 0 or dist.max() <= 2:
        return np.zeros((0, 2), int)
    d = dist.copy()
    out = []
    for _ in range(n):
        i = np.unravel_index(np.argmax(d), d.shape)
        if d[i] <= 2:
            break
        out.append(i)
        r = max(3, int(dist[i]))
        y, x = i
        d[max(0, y - 2 * r) : y + 2 * r + 1, max(0, x - 2 * r) : x + 2 * r + 1] = 0
    return np.array(out, int).reshape(-1, 2)


def sam_outline(
    proj: np.ndarray,
    mask: np.ndarray,
    pts: np.ndarray,
    normals: np.ndarray,
    up: np.ndarray,
    down: np.ndarray,
    segmenter: Segmenter,
    max_side: int = 1024,
) -> np.ndarray:
    """Nerve outline on the full-resolution grid, from prompts built on the classical result."""
    scale = min(1.0, max_side / max(proj.shape))
    small = lambda a, order: ndi.zoom(a, scale, order=order) if scale < 1 else a  # noqa: E731
    img = small(np.log1p(np.clip(proj - proj.min(), 0, None)).astype(np.float32), 1)
    m = small(mask.astype(np.uint8), 0) > 0
    width = float(np.median(up + down)) * scale
    prompts, tube = prompts_along(m, pts * scale, normals, up * scale, down * scale, piece_px=3 * width)
    masks = segmenter(img, prompts)
    joined = np.zeros(img.shape, bool)
    for pr, mk in zip(prompts, masks):
        y0, x0, y1, x1 = (int(round(v)) for v in pr["box"])
        joined[y0 : y1 + 1, x0 : x1 + 1] |= mk[y0 : y1 + 1, x0 : x1 + 1]
    joined = ndi.binary_fill_holes(ndi.binary_closing(joined, iterations=2))
    labels, n = ndi.label(joined)
    if n == 0:
        return mask
    hits = np.bincount(labels[tube & joined], minlength=n + 1)
    hits[0] = 0
    keep = labels == int(np.argmax(hits))
    if scale < 1:
        from skimage.transform import resize

        keep = resize(keep, proj.shape, order=0, anti_aliasing=False, preserve_range=True).astype(bool)
    return keep
