"""Score pipeline output against ground-truth SWCs (any source: synthetic, manual SNT, Dryad).

Metrics per soma (node spacing ~1 um, so node fractions approximate cable fractions):
  recall      share of that soma's ground-truth nodes within `tol` of its output skeleton
  purity      share of output nodes (matched to any ground truth) that belong to the right soma
  sholl_mae   mean |intersections_out - intersections_gt| over shells
"""
from __future__ import annotations

from pathlib import Path

import navis
import numpy as np
import pandas as pd
from scipy.spatial import cKDTree


def _xyz(n):
    return n.nodes[["x", "y", "z"]].to_numpy(float)


def _dense(n, step=0.5):
    return navis.resample_skeleton(n, resample_to=step)


def evaluate(result_dir: str | Path, gt_swcs: dict[int, str | Path], tol: float = 1.5,
             sholl_step: float = 5, sholl_max: float = 60) -> pd.DataFrame:
    result_dir = Path(result_dir)
    gt = {k: _dense(navis.read_swc(str(p), units="um")) for k, p in gt_swcs.items()}
    all_gt = np.vstack([_xyz(n) for n in gt.values()])
    all_lab = np.concatenate([[k] * len(n.nodes) for k, n in gt.items()])
    kd_all = cKDTree(all_gt)
    radii = np.arange(sholl_step, sholl_max + sholl_step, sholl_step)
    rows = []
    for k, g in gt.items():
        p = result_dir / "cells" / f"soma_{k}.swc"
        if not p.exists():
            rows.append({"soma": k, "recall": 0.0, "purity": np.nan, "sholl_mae": np.nan})
            continue
        o = _dense(navis.read_swc(str(p), units="um"))
        oxyz = _xyz(o)
        d_rec, _ = cKDTree(oxyz).query(_xyz(g))
        d, idx = kd_all.query(oxyz)
        matched = d <= tol
        purity = float((all_lab[idx[matched]] == k).mean()) if matched.any() else np.nan
        sg = navis.sholl_analysis(g, radii=radii, center="root")["intersections"].to_numpy()
        so = navis.sholl_analysis(o, radii=radii, center="root")["intersections"].to_numpy()
        rows.append({"soma": k, "recall": float((d_rec <= tol).mean()), "purity": purity,
                     "sholl_mae": float(np.abs(sg - so).mean()),
                     "cable_gt_um": float(g.cable_length), "cable_out_um": float(o.cable_length)})
    return pd.DataFrame(rows)
