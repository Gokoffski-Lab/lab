"""Soma labels (Cellpose 3D) -> filtered label image + centroids in micrometres."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy import ndimage as ndi


@dataclass
class Soma:
    label: int
    centroid_zyx_um: np.ndarray   # physical position, array-axis order
    volume_um3: float
    selected: bool                # measured and reported (others only compete in E-Cut)

    @property
    def centroid_xyz_um(self) -> np.ndarray:
        return self.centroid_zyx_um[::-1]


def load_somata(labels: np.ndarray, voxel_zyx, cfg: dict) -> tuple[np.ndarray, list[Soma]]:
    """Filter tiny labels and compute centroids. Returns (filtered labels, somata)."""
    sc = cfg["somata"]
    vox_vol = float(np.prod(voxel_zyx))
    ids, counts = np.unique(labels[labels > 0], return_counts=True)
    keep = ids[counts * vox_vol >= sc["min_volume_um3"]]
    labels = np.where(np.isin(labels, keep), labels, 0).astype(labels.dtype)
    centroids = ndi.center_of_mass(labels > 0, labels, keep) if len(keep) else []
    select = sc["select"]
    chosen = set(int(i) for i in keep) if select in ("all", None) else set(int(i) for i in select)
    missing = chosen - set(int(i) for i in keep)
    if missing and select not in ("all", None):
        raise ValueError(f"selected soma labels not found (or too small): {sorted(missing)}")
    somata = []
    for lab, c, n in zip(keep, centroids, counts[np.isin(ids, keep)]):
        somata.append(Soma(int(lab), np.asarray(c) * np.asarray(voxel_zyx), float(n * vox_vol),
                           int(lab) in chosen))
    return labels, somata


def run_cellpose_3d(image: np.ndarray, voxel_zyx, diameter_um: float = 15.0,
                    model_type: str = "cyto3", gpu: bool = True) -> np.ndarray:
    """Optional: segment somata with Cellpose in 3D. Requires `pip install cellpose`.

    Not exercised by the test suite (no GPU / torch in CI); check masks before trusting them.
    """
    from cellpose import models  # imported lazily

    z, y, x = voxel_zyx
    try:  # Cellpose 2/3
        model = models.CellposeModel(gpu=gpu, model_type=model_type)
    except TypeError:  # Cellpose 4 (cpsam) dropped model_type
        model = models.CellposeModel(gpu=gpu)
    out = model.eval(image, do_3D=True, z_axis=0, channel_axis=None,
                     diameter=diameter_um / x, anisotropy=z / x)
    return np.asarray(out[0]).astype(np.uint32)
