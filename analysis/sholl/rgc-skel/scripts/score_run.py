"""Score an rgc-skel result folder against its own image when no hand tracing exists.

Proxies (all in micrometres):
  recall     share of confident dendrite voxels (smoothed signal >= --sig-thr, outside somata)
             within --tol of any per-cell skeleton node
  precision  share of skeleton nodes (soma node excluded) whose smoothed signal >= --node-thr
  tips/100um terminal points per 100 um of cable (spur rate)
Writes score.json in the result folder and prints it.

    python scripts/score_run.py runs/run1/crop01 data/crops/crop01.tif
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
import tifffile
from scipy import ndimage as ndi
from scipy.spatial import cKDTree


def read_swc(p):
    return pd.read_csv(p, sep=r"\s+", comment="#", header=None,
                       names=["id", "t", "x", "y", "z", "r", "parent"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("result", type=Path)
    ap.add_argument("image", type=Path)
    ap.add_argument("--tol", type=float, default=1.5)
    ap.add_argument("--sig-thr", type=float, default=125, help="confident dendrite, smoothed counts")
    ap.add_argument("--exclude", type=Path, default=None,
                    help="label TIFF of regions left out of recall (default: <image>_somas.tif)")
    ap.add_argument("--node-thr", type=float, default=103, help="node is on signal, smoothed counts")
    args = ap.parse_args()

    run = json.loads((args.result / "run.json").read_text())
    vx, vy, vz = run["config"]["voxel_size_um"]
    img = tifffile.imread(args.image).astype(np.float32)
    somas = tifffile.imread(args.exclude or args.image.with_name(args.image.stem + "_somas.tif"))
    sm = ndi.gaussian_filter(img, (0.3 / vz, 0.3 / vy, 0.3 / vx))
    soma_zone = ndi.binary_dilation(somas > 0, iterations=3)

    swcs = sorted((args.result / "cells").glob("soma_*.swc"))
    nodes = [read_swc(p) for p in swcs]
    out = {"n_cells": len(swcs), "flags": run["flags"], "seconds": run["seconds"],
           "foreground_fraction": run["foreground"].get("foreground_fraction")}
    if not nodes:
        out.update(recall=0.0, precision=None)
    else:
        allp = pd.concat(nodes)
        pts = allp[["z", "y", "x"]].to_numpy(float)
        tree = cKDTree(pts)
        sig = np.argwhere((sm >= args.sig_thr) & ~soma_zone) * np.array([vz, vy, vx])
        if len(sig) > 400_000:
            sig = sig[np.random.default_rng(0).choice(len(sig), 400_000, replace=False)]
        d, _ = tree.query(sig, distance_upper_bound=args.tol)
        out["recall"] = round(float(np.isfinite(d).mean()), 3)
        dend = allp[allp["parent"] != -1]
        idx = np.round(dend[["z", "y", "x"]].to_numpy(float) / [vz, vy, vx]).astype(int)
        idx = np.clip(idx, 0, np.array(sm.shape) - 1)
        out["precision"] = round(float((sm[tuple(idx.T)] >= args.node_thr).mean()), 3)
    m = pd.read_csv(args.result / "morphometry.csv") if (args.result / "morphometry.csv").stat().st_size > 1 else pd.DataFrame()
    if len(m):
        cable = m["cable_length_um"].sum() if "cable_length_um" in m else np.nan
        tips = m["n_tips"].sum() if "n_tips" in m else np.nan
        out["total_cable_um"] = round(float(cable), 1)
        out["tips_per_100um"] = round(float(100 * tips / cable), 2) if cable else None
        out["per_cell"] = m.drop(columns=[c for c in ("image",) if c in m]).round(2).to_dict("records")
    (args.result / "score.json").write_text(json.dumps(out, indent=2, default=str))
    print(json.dumps({k: v for k, v in out.items() if k != "per_cell"}, indent=2, default=str))


if __name__ == "__main__":
    main()
