"""Classical soma detection (no Cellpose) for sparse-labelled RGCs in deconvolved stacks.

Smooth, then open with a box wider than any dendrite so only somata survive, threshold,
split touching somata by watershed, keep blobs in a volume range, drop deconvolution
ringing ghosts, and optionally grow each soma into its own glow.

All functions take voxel size in (z, y, x) micrometres.
"""
from __future__ import annotations

import numpy as np
from scipy import ndimage as ndi
from skimage.feature import peak_local_max
from skimage.measure import regionprops
from skimage.segmentation import expand_labels, watershed

DEFAULTS = dict(sigma_um=0.6, open_um=2.5, thr_k_mad=8.0, thr=None, min_contrast_k_mad=15.0,
                min_um3=150.0, max_um3=6000.0,
                split_min_dist_um=8.0, ghost_overlap=0.5,
                grow_xy_um=4.0, grow_z_um=10.0, grow_frac=0.15, grow_sigma_um=0.8)


def smooth_open(img: np.ndarray, vox_zyx, sigma_um=0.6, open_um=2.5):
    """Return (smoothed, opened) float32 images.

    The opening is a separable box min/max filter: a ball footprint is far too slow on
    10^8-voxel volumes, and a box of the soma radius removes dendrites just as well.
    """
    sm = ndi.gaussian_filter(img.astype(np.float32), [sigma_um / v for v in vox_zyx])
    size = [max(3, 2 * int(round(open_um / v)) + 1) for v in vox_zyx]
    opened = ndi.maximum_filter(ndi.minimum_filter(sm, size=size), size=size)
    return sm, opened


def robust_stats(values: np.ndarray) -> tuple[float, float]:
    """(median, MAD scaled to a Gaussian SD)."""
    med = float(np.median(values))
    return med, 1.4826 * float(np.median(np.abs(values - med)))


def noise_threshold(median: float, mad: float, k: float) -> float:
    """Soma threshold on the opened image: k robust SDs above its background.

    Depends on noise, not on how much of the volume is soma, so one rule works for a crop packed
    with somata and for a whole field where they are a tiny share of the voxels. On the tuning
    crop: opened background 99.08 +- 0.36, somata 103-116, k = 8 -> 102.0.
    """
    return median + k * mad


def segment(sm: np.ndarray, opened: np.ndarray, thr: float, vox_zyx, min_um3=150.0, max_um3=6000.0,
            split_min_dist_um=8.0, ghost_overlap=0.5, min_mean=None, log=print, **_):
    """Threshold the opened image and split it into somata. Returns a uint32 label image (1..n).

    min_mean: drop blobs whose mean smoothed intensity is below this (dim background bumps).
    """
    mask = ndi.binary_fill_holes(opened > thr)
    if not mask.any():
        return np.zeros(mask.shape, np.uint32)
    dist = ndi.distance_transform_edt(mask, sampling=vox_zyx)
    peaks = peak_local_max(dist, min_distance=max(1, int(round(split_min_dist_um / vox_zyx[1]))),
                           labels=ndi.label(mask)[0], exclude_border=False)
    markers = np.zeros(mask.shape, np.int32)
    markers[tuple(peaks.T)] = np.arange(1, len(peaks) + 1)
    lab = watershed(-dist, markers, mask=mask)
    v_um3 = float(np.prod(vox_zyx))
    props = [p for p in regionprops(lab, intensity_image=sm) if min_um3 <= p.area * v_um3 <= max_um3
             and (min_mean is None or p.intensity_mean >= min_mean)]
    # deconvolution ringing repeats a bright soma as dimmer ghosts above/below it in z:
    # of two blobs whose XY footprints mostly overlap, drop the dimmer one
    feet = {p.label: lab[p.slice].max(0) == p.label for p in props}
    ghosts = set()
    for a in props:
        ay, ax = a.slice[1:]
        for b in props:
            if a.label == b.label or b.intensity_mean <= a.intensity_mean:
                continue
            by, bx = b.slice[1:]
            y0, y1 = max(ay.start, by.start), min(ay.stop, by.stop)
            x0, x1 = max(ax.start, bx.start), min(ax.stop, bx.stop)
            if y0 >= y1 or x0 >= x1:
                continue
            fa = feet[a.label][y0 - ay.start:y1 - ay.start, x0 - ax.start:x1 - ax.start]
            fb = feet[b.label][y0 - by.start:y1 - by.start, x0 - bx.start:x1 - bx.start]
            # compare with the smaller footprint: ringing lobes are often wider than the soma
            if (fa & fb).sum() > ghost_overlap * min(feet[a.label].sum(), feet[b.label].sum()):
                ghosts.add(a.label)
                break
    if ghosts:
        log(f"  dropped {len(ghosts)} ringing ghost(s) under brighter somata")
    out = np.zeros(lab.shape, np.uint32)
    k = 0
    for p in props:
        if p.label not in ghosts:
            k += 1
            out[p.slice][lab[p.slice] == p.label] = k
    return out


def grow(lab: np.ndarray, sm: np.ndarray, vox_zyx, bg: float, grow_xy_um=4.0, grow_z_um=10.0,
         grow_frac=0.15, **_):
    """Grow each soma into its own glow and axial ringing.

    A voxel joins a soma if it is within grow_xy_um laterally / grow_z_um axially and brighter
    than bg + grow_frac * (that soma's mean - bg). The pipeline merges every skeleton vertex inside
    a soma label into one node, so glow covered here cannot sprout spurs.
    """
    if grow_xy_um <= 0 or lab.max() == 0:
        return lab
    grown = expand_labels(lab, distance=grow_xy_um,
                          spacing=(vox_zyx[0] * grow_xy_um / grow_z_um, vox_zyx[1], vox_zyx[2]))
    out = lab.copy()
    free = lab == 0
    for p in regionprops(lab, intensity_image=sm):
        thr = bg + grow_frac * (p.intensity_mean - bg)
        out[(grown == p.label) & free & (sm >= thr)] = p.label
    return out


def detect(img: np.ndarray, vox_zyx, thr=None, do_grow=False, log=print, **params):
    """One-shot detection on an in-memory volume. Returns (labels, threshold used)."""
    p = {**DEFAULTS, **params}
    sm, opened = smooth_open(img, vox_zyx, p["sigma_um"], p["open_um"])
    if thr is None:
        thr = noise_threshold(*robust_stats(opened), p["thr_k_mad"])
    bg, mad = robust_stats(sm)
    lab = segment(sm, opened, thr, vox_zyx, log=log, min_mean=bg + p["min_contrast_k_mad"] * mad,
                  **{k: v for k, v in p.items() if k != "thr"})
    if do_grow:
        g = {k: p[k] for k in ("grow_xy_um", "grow_z_um", "grow_frac")}
        sm_g = ndi.gaussian_filter(img.astype(np.float32), [p["grow_sigma_um"] / v for v in vox_zyx])
        lab = grow(lab, sm_g, vox_zyx, float(np.median(sm_g)), **g)
    return lab, thr
