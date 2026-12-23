"""One field of view: image + Cellpose soma labels -> per-cell SWC, Sholl and morphometry."""
from __future__ import annotations

import json
import time
from importlib.metadata import version
from pathlib import Path

import numpy as np
import pandas as pd

from . import io as rio
from .assign import split_cluster
from .config import voxel_zyx
from .foreground import make_foreground
from .measure import clean, morphometry, neuron_rows, rows_to_swc_text, sholl, to_neuron
from .qc import qc_figure
from .skeleton import skeletonize_mask
from .somata import load_somata


def _versions() -> dict:
    out = {}
    for pkg in ("kimimaro", "E-Cut", "navis", "numpy", "scikit-image"):
        try:
            out[pkg] = version(pkg)
        except Exception:
            out[pkg] = "unknown"
    return out


def run_field(image_path, cfg: dict, out_root, soma_labels_path=None, prob_path=None,
              parallel: int = 1, log=print) -> dict:
    t0 = time.time()
    image_path = Path(image_path)
    out = Path(out_root) / image_path.stem
    (out / "cells").mkdir(parents=True, exist_ok=True)

    # --- load -------------------------------------------------------------------------
    image, vox_file = rio.read_image(image_path, channel=cfg["input"]["channel"])
    if cfg["voxel_size_from_file"] and vox_file:
        cfg = {**cfg, "voxel_size_um": list(vox_file)}
    vz = voxel_zyx(cfg)
    soma_labels_path = soma_labels_path or rio.find_companion(image_path, cfg["input"]["soma_labels_suffix"])
    if soma_labels_path is None:
        raise FileNotFoundError(f"No Cellpose soma label image for {image_path.name} "
                                f"(expected {image_path.stem}{cfg['input']['soma_labels_suffix']}.tif)")
    labels, _ = rio.read_tiff(soma_labels_path)
    if labels.shape != image.shape:
        raise ValueError(f"soma labels {labels.shape} do not match image {image.shape}")
    prob = None
    prob_path = prob_path or rio.find_companion(image_path, cfg["input"]["probability_suffix"])
    if prob_path is not None:
        prob, _ = rio.read_tiff(prob_path)
    log(f"[{image_path.name}] shape {image.shape}, voxel zyx {vz} um")

    # --- somata, foreground, skeleton ----------------------------------------------------
    labels, somata = load_somata(labels, vz, cfg)
    log(f"  somata: {len(somata)} ({sum(s.selected for s in somata)} selected)")
    if prob is not None and cfg["foreground"]["method"] != "probability":
        log("  note: probability map found but foreground.method is not 'probability'; ignoring it")
    mask, fg_info = make_foreground(image, vz, cfg, prob=prob, soma_labels=labels)
    log(f"  foreground: {fg_info}")
    if cfg["output"]["write_foreground"]:
        rio.write_tiff(out / "foreground.tif", mask, voxel_xyz=cfg["voxel_size_um"])

    clusters, flags = skeletonize_mask(mask, labels, somata, vz, cfg, parallel=parallel)
    log(f"  skeleton clusters: {len(clusters)}; somata per cluster: "
        f"{[len(c.soma_nodes) for c in clusters]}")

    # --- assign dendrites to somata, measure ---------------------------------------------
    selected = {s.label for s in somata if s.selected}
    extent_xy = np.array([image.shape[2] * vz[2], image.shape[1] * vz[1]])
    margin = 2 * max(vz[1], vz[2])
    cells, sholls, rows_out = {}, {}, []
    for k, cl in enumerate(clusters):
        (out / f"cluster_{k}.swc").write_text(rows_to_swc_text(cl.swc))
        trees, split_info = split_cluster(cl, cfg)
        if split_info.get("ecut"):
            log(f"  cluster {k}: E-Cut {split_info}")
        for lab, rows in trees.items():
            if lab not in selected:
                continue
            n = clean(to_neuron(rows, f"soma_{lab}"), cfg)
            xy = n.nodes[["x", "y"]].to_numpy(float)
            border = bool(((xy < margin) | (xy > extent_xy - margin)).any())
            sh = sholl(n, cfg)
            (out / "cells" / f"soma_{lab}.swc").write_text(rows_to_swc_text(neuron_rows(n)))
            cells[lab], sholls[lab] = n, sh
            m = morphometry(n, sh, border)
            rows_out.append({"image": image_path.name, "soma": lab, "cluster": k,
                             "somata_in_cluster": len(cl.soma_nodes), **m})
    for lab in selected - set(cells):
        flags.setdefault(lab, "no arbor assigned")

    # --- write tables, QC, provenance ----------------------------------------------------
    morph = pd.DataFrame(rows_out)
    morph["flag"] = [flags.get(s, "") for s in morph["soma"]] if len(morph) else []
    morph.to_csv(out / "morphometry.csv", index=False)
    if sholls:
        long = pd.concat([t.assign(soma=lab, image=image_path.name) for lab, t in sholls.items()])
        long.to_csv(out / "sholl.csv", index=False)
    if cfg["output"]["write_qc_png"]:
        qc_figure(out / "qc.png", image, vz, cells, sholls, flags)
    run = {"image": str(image_path), "soma_labels": str(soma_labels_path),
           "probability": str(prob_path) if prob_path else None, "config": cfg,
           "foreground": fg_info, "flags": {str(k): v for k, v in flags.items()},
           "n_cells": len(cells), "seconds": round(time.time() - t0, 1), "versions": _versions()}
    (out / "run.json").write_text(json.dumps(run, indent=2, default=str))
    log(f"  done: {len(cells)} cells, {len(flags)} flags, {run['seconds']} s -> {out}")
    return run
