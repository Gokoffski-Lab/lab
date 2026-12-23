"""Dendrite foreground mask from a raw stack or a probability map."""
from __future__ import annotations

import numpy as np
from scipy import ndimage as ndi
from skimage.filters import threshold_otsu
from skimage.morphology import remove_small_objects


def _sigma_vox(sigma_um: float, voxel_zyx) -> tuple[float, ...]:
    return tuple(sigma_um / v for v in voxel_zyx)


def _ball(radius_um: float, voxel_zyx) -> np.ndarray:
    r = [max(1, int(round(radius_um / v))) for v in voxel_zyx]
    zz, yy, xx = np.ogrid[-r[0]:r[0] + 1, -r[1]:r[1] + 1, -r[2]:r[2] + 1]
    return ((zz * voxel_zyx[0]) ** 2 + (yy * voxel_zyx[1]) ** 2 + (xx * voxel_zyx[2]) ** 2) <= radius_um ** 2


def make_foreground(image: np.ndarray, voxel_zyx, cfg: dict, prob: np.ndarray | None = None,
                    soma_labels: np.ndarray | None = None) -> tuple[np.ndarray, dict]:
    """Return (boolean mask, info dict).

    The soma mask is OR-ed in so every arbor stays connected to its cell body.
    """
    fg = cfg["foreground"]
    info = {}
    method = fg["method"]
    if method == "probability":
        if prob is None:
            raise ValueError("foreground.method = probability but no probability map was found")
        thr = 0.5 if fg["value"] is None else float(fg["value"])
        mask = prob.astype(np.float32) >= thr
        info["threshold"] = thr
    else:
        img = image.astype(np.float32)
        if fg["background_sigma_um"]:
            img = img - ndi.gaussian_filter(img, _sigma_vox(fg["background_sigma_um"], voxel_zyx))
        if fg["smooth_sigma_um"]:
            img = ndi.gaussian_filter(img, _sigma_vox(fg["smooth_sigma_um"], voxel_zyx))
        if method == "noise":
            # background-referenced: median + k * robust SD. Most voxels are background in
            # sparse-labelled stacks, so median/MAD estimate the noise floor.
            med = float(np.median(img))
            mad = float(np.median(np.abs(img - med))) * 1.4826
            thr = med + float(fg["noise_k"]) * mad
            info.update(background_median=med, background_sd=mad)
        elif method == "otsu":
            thr = float(threshold_otsu(img))
        elif method == "value":
            thr = float(fg["value"])
        else:
            raise ValueError(f"unknown foreground.method {method!r}")
        mask = img >= thr
        info["threshold"] = thr

    if fg["closing_um"]:
        mask = ndi.binary_closing(mask, structure=_ball(fg["closing_um"], voxel_zyx))
    if soma_labels is not None:
        mask |= soma_labels > 0
    mask = remove_small_objects(mask, max_size=int(fg["min_component_voxels"]) - 1)

    if fg["keep_only_soma_components"] and soma_labels is not None:
        cc, n = ndi.label(mask, structure=np.ones((3, 3, 3)))
        keep = np.unique(cc[soma_labels > 0])
        keep = keep[keep > 0]
        mask = np.isin(cc, keep)
        info["components_kept"] = int(len(keep))
    info["foreground_fraction"] = float(mask.mean())
    return mask, info
