"""Whole-field mode: a big Imaris file -> Zarr -> somata -> one task per soma -> merged tables.

Field folder layout (one per .ims file):

    <field>/field.zarr     ch<k> image (uint16), somas (uint32 labels), optional probmap
    <field>/somas.csv      one row per detected soma (global voxel + um coordinates)
    <field>/tasks.csv      one row per soma: the box cut out for its SLURM array task
    <field>/overview.png   max projection with somata and task boxes (display only)
    <field>/results/<field>_s<label>/   rgcskel output of each task (+ task.json)
    <field>/summary/       merged morphometry / Sholl, per-cell SWCs in field coordinates, status

Each task measures only its own soma; every other soma inside the box still competes in E-Cut.
Neighbouring arbors are therefore traced more than once, but tasks are independent, bounded in
size, and never need stitching across tile borders.
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import tempfile
import time
import traceback
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

from . import somadetect

ZARR = "field.zarr"


# --------------------------------------------------------------------------------------------
# Imaris -> Zarr
# --------------------------------------------------------------------------------------------
def _ims_attr(group, name):
    raw = group.attrs[name]
    return b"".join(raw).decode() if getattr(raw, "dtype", None) is not None and raw.dtype.kind == "S" \
        else str(raw)


def _level_size(f, level, channel):
    g = f[f"DataSet/ResolutionLevel {level}/TimePoint 0/Channel {channel}"]
    return tuple(int(_ims_attr(g, f"ImageSize{a}")) for a in ("Z", "Y", "X"))


def _trim_range(plane_means: np.ndarray, frac: float) -> tuple[int, int]:
    """Stitched/deconvolved files carry empty or dimmed padding planes at both z ends."""
    good = np.where(plane_means >= frac * np.median(plane_means))[0]
    return (int(good[0]), int(good[-1]) + 1) if len(good) else (0, len(plane_means))


def convert(ims: str | Path, field_dir: str | Path, channels=(2,), level=1, z_bin=1,
            chunks=(32, 256, 256), trim_frac=0.9, log=print) -> Path:
    """Copy channels of one resolution level of an .ims file into <field_dir>/field.zarr.

    Reads in z slabs, so memory is about one slab (chunks[0] * z_bin planes at full XY).
    z_bin > 1 averages neighbouring planes (near-isotropic voxels, fewer voxels to process).
    """
    import h5py
    import zarr

    field_dir = Path(field_dir)
    field_dir.mkdir(parents=True, exist_ok=True)
    root = zarr.open_group(field_dir / ZARR, mode="w")
    t0 = time.time()
    with h5py.File(ims, "r") as f:
        info = f["DataSetInfo/Image"]
        n0 = tuple(int(_ims_attr(info, a)) for a in ("Z", "Y", "X"))
        ext = [(float(_ims_attr(info, f"ExtMin{i}")), float(_ims_attr(info, f"ExtMax{i}"))) for i in (2, 1, 0)]
        vox0 = [(hi - lo) / n for (lo, hi), n in zip(ext, n0)]          # z, y, x
        meta = {"source": Path(ims).name, "level": level, "z_bin": z_bin, "channels": {}}
        for c in channels:
            nz, ny, nx = _level_size(f, level, c)
            vox = [vox0[0] * n0[0] / nz * z_bin, vox0[1] * n0[1] / ny, vox0[2] * n0[2] / nx]
            data = f[f"DataSet/ResolutionLevel {level}/TimePoint 0/Channel {c}/Data"]
            nzo = nz // z_bin
            arr = root.create_array(f"ch{c}", shape=(nzo, ny, nx), chunks=tuple(chunks), dtype="uint16",
                                    fill_value=0, overwrite=True)
            means = np.zeros(nzo)
            for zo in range(0, nzo, chunks[0]):
                zo1 = min(nzo, zo + chunks[0])
                slab = np.asarray(data[zo * z_bin:zo1 * z_bin, :ny, :nx])
                if z_bin > 1:
                    slab = slab.reshape(zo1 - zo, z_bin, ny, nx).mean(1).round().astype(np.uint16)
                arr[zo:zo1] = slab
                means[zo:zo1] = slab.reshape(zo1 - zo, -1).mean(1)
                log(f"  ch{c}: planes {zo1}/{nzo} ({time.time() - t0:.0f} s)")
            z_valid = _trim_range(means, trim_frac)
            try:
                name = _ims_attr(f[f"DataSetInfo/Channel {c}"], "Name")
            except KeyError:
                name = ""
            meta["channels"][str(c)] = {"name": name, "z_valid": list(z_valid),
                                        "plane_means": [round(float(m), 2) for m in means]}
            meta["voxel_size_um"] = [vox[2], vox[1], vox[0]]                 # x, y, z
            meta["shape_zyx"] = [nzo, ny, nx]
            log(f"  ch{c}: shape {(nzo, ny, nx)}, voxel xyz {[round(v, 4) for v in meta['voxel_size_um']]} um, "
                f"valid z {z_valid[0]}..{z_valid[1] - 1}")
    root.attrs["rgcskel"] = meta
    log(f"wrote {field_dir / ZARR} in {time.time() - t0:.0f} s")
    return field_dir / ZARR


def field_meta(field_dir) -> dict:
    import zarr
    return dict(zarr.open_group(Path(field_dir) / ZARR, mode="r").attrs["rgcskel"])


# --------------------------------------------------------------------------------------------
# Somata over the whole field (tiled, one global threshold)
# --------------------------------------------------------------------------------------------
def _tiles(ny, nx, tile, halo):
    for y0 in range(0, ny, tile):
        for x0 in range(0, nx, tile):
            core = (y0, min(ny, y0 + tile), x0, min(nx, x0 + tile))
            outer = (max(0, y0 - halo), min(ny, y0 + tile + halo), max(0, x0 - halo), min(nx, x0 + tile + halo))
            yield core, outer


def _read_tile(field_dir, channel, z_valid, outer):
    import zarr
    arr = zarr.open_group(Path(field_dir) / ZARR, mode="r")[f"ch{channel}"]
    y0, y1, x0, x1 = outer
    return np.asarray(arr[z_valid[0]:z_valid[1], y0:y1, x0:x1])


def _pass1(args):
    """Histograms of the opened (soma) and smoothed (background) images over the tile core."""
    field_dir, channel, z_valid, core, outer, vox, p = args
    img = _read_tile(field_dir, channel, z_valid, outer)
    sm, opened = somadetect.smooth_open(img, vox, p["sigma_um"], p["open_um"])
    cy, cx = core[0] - outer[0], core[2] - outer[2]
    sl = (slice(None), slice(cy, cy + core[1] - core[0]), slice(cx, cx + core[3] - core[2]))
    h_open = _hist(opened[sl])
    h_sm = _hist(sm[sl])
    return core, h_open, h_sm, img[sl].max(0)


HIST_STEP = 0.01      # intensity units per histogram bin: thresholds sit a few counts above background
HIST_BINS = 2 ** 20  # covers 0 .. ~10,485 intensity units; brighter values pile up in the last bin


def _hist(values: np.ndarray) -> np.ndarray:
    idx = np.clip(values / HIST_STEP, 0, HIST_BINS - 1).astype(np.int64)
    return np.bincount(idx.ravel(), minlength=HIST_BINS)


def _hist_quantile(h: np.ndarray, q: float) -> float:
    c = np.cumsum(h)
    return float(np.searchsorted(c, q * c[-1])) * HIST_STEP


def _hist_robust(h: np.ndarray) -> tuple[float, float]:
    """(median, MAD scaled to SD) from a histogram."""
    med = _hist_quantile(h, 0.5)
    centres = np.arange(len(h)) * HIST_STEP
    dev = np.abs(centres - med)
    order = np.argsort(dev, kind="stable")
    c = np.cumsum(h[order])
    mad = dev[order][np.searchsorted(c, 0.5 * c[-1])]
    return med, 1.4826 * float(mad)


def _pass2(args):
    """Segment one tile; return the somata whose centroid lies in the tile core."""
    field_dir, channel, z_valid, core, outer, vox, p, thr, bg, min_mean, shape_yx = args
    from scipy import ndimage as ndi
    from skimage.measure import regionprops

    img = _read_tile(field_dir, channel, z_valid, outer)
    sm, opened = somadetect.smooth_open(img, vox, p["sigma_um"], p["open_um"])
    lab = somadetect.segment(sm, opened, thr, vox, log=lambda *a: None, min_mean=min_mean,
                             **{k: v for k, v in p.items() if k != "thr"})
    del opened
    if p.get("grow", True) and lab.max():
        sm_g = ndi.gaussian_filter(img.astype(np.float32), [p["grow_sigma_um"] / v for v in vox])
        lab = somadetect.grow(lab, sm_g, vox, bg, **p)
    blobs = []
    v_um3 = float(np.prod(vox))
    for r in regionprops(lab, intensity_image=sm):
        cz, cy, cx = r.centroid
        gy, gx = cy + outer[0], cx + outer[2]
        if not (core[0] <= gy < core[1] and core[2] <= gx < core[3]):
            continue                                  # belongs to a neighbouring tile
        ys, xs = r.slice[1:]
        cut = ((ys.start == 0 and outer[0] > 0) or (xs.start == 0 and outer[2] > 0)
               or (ys.stop == lab.shape[1] and outer[1] < shape_yx[0])
               or (xs.stop == lab.shape[2] and outer[3] < shape_yx[1]))
        z0 = z_valid[0]
        sl_g = (slice(r.slice[0].start + z0, r.slice[0].stop + z0),
                slice(r.slice[1].start + outer[0], r.slice[1].stop + outer[0]),
                slice(r.slice[2].start + outer[2], r.slice[2].stop + outer[2]))
        blobs.append(dict(slices=sl_g, mask=r.image, z=cz + z0, y=gy, x=gx,
                          volume_um3=r.area * v_um3, intensity_mean=float(r.intensity_mean),
                          cut_by_tile=bool(cut)))
    return core, blobs


def detect_somata(field_dir, cfg: dict, parallel: int = 1, log=print) -> pd.DataFrame:
    """Detect somata over the whole field; writes field.zarr/somas, somas.csv and mip.npy."""
    import zarr

    field_dir = Path(field_dir)
    fc = cfg["field"]
    p = {**somadetect.DEFAULTS, **fc["soma"]}
    meta = field_meta(field_dir)
    c = fc["channel"]
    z_valid = meta["channels"][str(c)]["z_valid"]
    vx, vy, vz = meta["voxel_size_um"]
    vox = (vz, vy, vx)
    nz, ny, nx = meta["shape_zyx"]
    tile = int(round(fc["tile_um"] / vy))
    halo = int(round(fc["halo_um"] / vy))
    tiles = list(_tiles(ny, nx, tile, halo))
    log(f"{len(tiles)} tiles of {tile} px (+{halo} px halo), z {z_valid[0]}..{z_valid[1] - 1}, {parallel} worker(s)")
    pool = ProcessPoolExecutor(parallel) if parallel > 1 else None
    run = pool.map if pool else map

    t0 = time.time()
    h_open = np.zeros(HIST_BINS, np.int64)
    h_sm = np.zeros(HIST_BINS, np.int64)
    mip = np.zeros((ny, nx), np.uint16)
    for k, (core, ho, hs, m) in enumerate(run(_pass1, [(field_dir, c, z_valid, co, ou, vox, p) for co, ou in tiles])):
        h_open += ho
        h_sm += hs
        mip[core[0]:core[1], core[2]:core[3]] = m
        log(f"  pass 1: tile {k + 1}/{len(tiles)} ({time.time() - t0:.0f} s)")
    np.save(field_dir / "mip.npy", mip)
    bg_open, mad_open = _hist_robust(h_open)
    bg, mad = _hist_robust(h_sm)
    thr = p["thr"] if p["thr"] is not None else somadetect.noise_threshold(bg_open, mad_open, p["thr_k_mad"])
    min_mean = bg + p["min_contrast_k_mad"] * mad
    log(f"  opened image {bg_open:.2f} +- {mad_open:.3f} -> soma threshold {thr:.2f}; "
        f"background {bg:.2f} +- {mad:.3f} -> soma mean >= {min_mean:.2f}")

    root = zarr.open_group(field_dir / ZARR, mode="a")
    labels = root.create_array("somas", shape=(nz, ny, nx), chunks=root[f"ch{c}"].chunks, dtype="uint32",
                               fill_value=0, overwrite=True)
    rows = []
    for k, (core, blobs) in enumerate(run(_pass2, [(field_dir, c, z_valid, co, ou, vox, p, thr, bg, min_mean, (ny, nx))
                                                   for co, ou in tiles])):
        for b in blobs:
            lab_id = len(rows) + 1
            cur = np.asarray(labels[b["slices"]])
            cur[b["mask"]] = lab_id
            labels[b["slices"]] = cur
            rows.append(dict(label=lab_id, z=b["z"], y=b["y"], x=b["x"], z_um=b["z"] * vz, y_um=b["y"] * vy,
                             x_um=b["x"] * vx, volume_um3=b["volume_um3"], intensity_mean=b["intensity_mean"],
                             cut_by_tile=b["cut_by_tile"]))
        log(f"  pass 2: tile {k + 1}/{len(tiles)}, somata so far {len(rows)} ({time.time() - t0:.0f} s)")
    if pool:
        pool.shutdown()
    df = pd.DataFrame(rows, columns=["label", "z", "y", "x", "z_um", "y_um", "x_um", "volume_um3", "intensity_mean",
                               "cut_by_tile"])
    df.round(3).to_csv(field_dir / "somas.csv", index=False)
    root.attrs["rgcskel"] = {**meta, "somata": {"threshold": thr, "background": bg, "min_mean": min_mean,
                                               "n": len(df), "params": p}}
    log(f"{len(df)} somata -> {field_dir / 'somas.csv'}")
    if df.cut_by_tile.any():
        log(f"  warning: {int(df.cut_by_tile.sum())} soma(s) reach a tile edge; raise field.halo_um")
    return df


# --------------------------------------------------------------------------------------------
# One task per soma
# --------------------------------------------------------------------------------------------
def make_tasks(field_dir, cfg: dict, log=print) -> pd.DataFrame:
    """Box of +-box_radius_um (XY) around each soma, valid z range; writes tasks.csv + overview.png."""
    field_dir = Path(field_dir)
    fc = cfg["field"]
    meta = field_meta(field_dir)
    somas = pd.read_csv(field_dir / "somas.csv")
    if fc.get("min_soma_um3"):
        somas = somas[somas.volume_um3 >= fc["min_soma_um3"]]
    vx, vy, _ = meta["voxel_size_um"]
    nz, ny, nx = meta["shape_zyx"]
    z0, z1 = meta["channels"][str(fc["channel"])]["z_valid"]
    ry, rx = int(round(fc["box_radius_um"] / vy)), int(round(fc["box_radius_um"] / vx))
    rows = []
    for s in somas.itertuples():
        y0, y1 = int(s.y) - ry, int(s.y) + ry + 1
        x0, x1 = int(s.x) - rx, int(s.x) + rx + 1
        clipped = y0 < 0 or x0 < 0 or y1 > ny or x1 > nx
        y0, y1, x0, x1 = max(0, y0), min(ny, y1), max(0, x0), min(nx, x1)
        inside = somas[(somas.y >= y0) & (somas.y < y1) & (somas.x >= x0) & (somas.x < x1)]
        rows.append(dict(task=len(rows), soma=int(s.label), z0=z0, z1=z1, y0=y0, y1=y1, x0=x0, x1=x1,
                         box_clipped=clipped, somata_in_box=len(inside),
                         mvoxels=round((z1 - z0) * (y1 - y0) * (x1 - x0) / 1e6, 1)))
    tasks = pd.DataFrame(rows)
    tasks.to_csv(field_dir / "tasks.csv", index=False)
    log(f"{len(tasks)} tasks -> {field_dir / 'tasks.csv'} "
        f"({int(tasks.box_clipped.sum()) if len(tasks) else 0} boxes clipped at the field edge)")
    _overview(field_dir, somas, tasks, meta)
    return tasks


def _mip_image(field_dir):
    mip = np.load(Path(field_dir) / "mip.npy").astype(float)
    lo, hi = np.percentile(mip, (1, 99.7))
    return np.clip((mip - lo) / max(hi - lo, 1e-9), 0, 1)


def _overview(field_dir, somas, tasks, meta):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle

    vx, vy, _ = meta["voxel_size_um"]
    mip = _mip_image(field_dir)
    fig, ax = plt.subplots(figsize=(10, 10))
    ax.imshow(mip, cmap="gray", extent=(0, mip.shape[1] * vx, mip.shape[0] * vy, 0))
    for t in tasks.itertuples():
        ax.add_patch(Rectangle((t.x0 * vx, t.y0 * vy), (t.x1 - t.x0) * vx, (t.y1 - t.y0) * vy,
                               fill=False, lw=0.6, ec="tab:cyan", alpha=0.5))
    ax.scatter(somas.x_um, somas.y_um, s=30, facecolors="none", edgecolors="tab:red")
    for s in somas.itertuples():
        ax.annotate(str(s.label), (s.x_um, s.y_um), color="yellow", fontsize=7, xytext=(4, 4),
                    textcoords="offset points")
    ax.set_title(f"{meta['source'][:60]}: {len(somas)} somata (XY max projection, display only)", fontsize=8)
    ax.set_xlabel("x (um)")
    ax.set_ylabel("y (um)")
    fig.savefig(Path(field_dir) / "overview.png", dpi=150, bbox_inches="tight")
    plt.close(fig)


# --------------------------------------------------------------------------------------------
# Run one task (one SLURM array element)
# --------------------------------------------------------------------------------------------
def task_name(field_dir, soma: int) -> str:
    return f"{Path(field_dir).name}_s{soma:04d}"


def run_task(field_dir, index: int, cfg: dict, parallel: int = 1, force: bool = False,
             keep_inputs: bool = False, log=print) -> Path:
    """Cut the task's box out of field.zarr, run rgcskel on it, measure only the task's soma."""
    import zarr

    from . import io as rio
    from .pipeline import run_field

    field_dir = Path(field_dir)
    t = pd.read_csv(field_dir / "tasks.csv").iloc[index]
    name = task_name(field_dir, int(t.soma))
    res = field_dir / "results" / name
    if (res / "run.json").exists() and not force:
        log(f"task {index} ({name}) already done; skipping (use --force to redo)")
        return res
    meta = field_meta(field_dir)
    root = zarr.open_group(field_dir / ZARR, mode="r")
    sl = (slice(int(t.z0), int(t.z1)), slice(int(t.y0), int(t.y1)), slice(int(t.x0), int(t.x1)))
    vox = meta["voxel_size_um"]

    tmp_root = Path(os.environ.get("TMPDIR", tempfile.gettempdir()))
    tmp = Path(tempfile.mkdtemp(prefix=f"{name}_", dir=tmp_root)) if not keep_inputs else res.parent / "_inputs"
    tmp.mkdir(parents=True, exist_ok=True)
    try:
        img_p = tmp / f"{name}.tif"
        som_p = tmp / f"{name}_somas.tif"
        rio.write_tiff(img_p, np.asarray(root[f"ch{cfg['field']['channel']}"][sl]), voxel_xyz=vox)
        somas = np.asarray(root["somas"][sl])
        if somas.max() > np.iinfo(np.uint16).max:
            raise ValueError("more than 65535 soma labels; ImageJ TIFF labels are 16-bit")
        rio.write_tiff(som_p, somas.astype(np.uint16), voxel_xyz=vox)
        prob_p = None
        if "probmap" in root:
            prob_p = tmp / f"{name}_probmap.tif"
            rio.write_tiff(prob_p, np.asarray(root["probmap"][sl]), voxel_xyz=vox)
        c = copy.deepcopy(cfg)
        c["voxel_size_um"] = list(vox)
        c["voxel_size_from_file"] = False
        c["input"]["channel"] = None
        c["somata"]["select"] = [int(t.soma)]
        log(f"task {index}: soma {int(t.soma)}, box zyx {[(s.start, s.stop) for s in sl]}, "
            f"{int(t.somata_in_box)} somata in box")
        try:
            run_field(img_p, c, field_dir / "results", soma_labels_path=som_p, prob_path=prob_p,
                      parallel=parallel, log=log)
        except Exception:
            res.mkdir(parents=True, exist_ok=True)
            (res / "failed.txt").write_text(traceback.format_exc())
            raise
        (res / "failed.txt").unlink(missing_ok=True)
        offset = [int(t.x0) * vox[0], int(t.y0) * vox[1], int(t.z0) * vox[2]]
        (res / "task.json").write_text(json.dumps({
            "task": int(index), "soma": int(t.soma), "box_zyx": [[s.start, s.stop] for s in sl],
            "offset_xyz_um": offset, "box_clipped": bool(t.box_clipped),
            "somata_in_box": int(t.somata_in_box)}, indent=2))
    finally:
        if not keep_inputs:
            shutil.rmtree(tmp, ignore_errors=True)
    return res


# --------------------------------------------------------------------------------------------
# Merge
# --------------------------------------------------------------------------------------------
def _shift_swc(text: str, off) -> str:
    out = []
    for line in text.splitlines():
        parts = line.split()
        if line.startswith("#") or len(parts) < 7:
            out.append(line)
            continue
        for i in range(3):
            parts[2 + i] = f"{float(parts[2 + i]) + off[i]:.3f}"
        out.append(" ".join(parts))
    return "\n".join(out) + "\n"


def collect(field_dir, log=print) -> pd.DataFrame:
    """Merge per-task results into <field>/summary/. Returns the status table."""
    field_dir = Path(field_dir)
    tasks = pd.read_csv(field_dir / "tasks.csv")
    somas = pd.read_csv(field_dir / "somas.csv").set_index("label")
    summ = field_dir / "summary"
    (summ / "cells").mkdir(parents=True, exist_ok=True)
    morph, sholl, status, trees = [], [], [], {}
    for t in tasks.itertuples():
        name = task_name(field_dir, t.soma)
        res = field_dir / "results" / name
        st = dict(task=t.task, soma=t.soma, box_clipped=t.box_clipped, somata_in_box=t.somata_in_box)
        if (res / "failed.txt").exists():
            st["status"] = "failed"
            st["error"] = (res / "failed.txt").read_text().strip().splitlines()[-1][:200]
        elif not (res / "task.json").exists():
            st["status"] = "missing"
        else:
            info = json.loads((res / "task.json").read_text())
            run = json.loads((res / "run.json").read_text())
            st["status"] = "ok"
            st["seconds"] = run.get("seconds")
            st["flags"] = json.dumps(run.get("flags", {}))[:300]
            m = res / "morphometry.csv"
            if m.exists():
                df = pd.read_csv(m)
                df = df[df.soma == t.soma].assign(field=field_dir.name, task=t.task,
                                                  box_clipped=t.box_clipped, somata_in_box=t.somata_in_box,
                                                  soma_x_um=somas.loc[t.soma, "x_um"],
                                                  soma_y_um=somas.loc[t.soma, "y_um"],
                                                  soma_z_um=somas.loc[t.soma, "z_um"])
                morph.append(df)
            s = res / "sholl.csv"
            if s.exists():
                df = pd.read_csv(s)
                sholl.append(df[df.soma == t.soma].assign(field=field_dir.name))
            swc = res / "cells" / f"soma_{t.soma}.swc"
            if swc.exists():
                shifted = _shift_swc(swc.read_text(), info["offset_xyz_um"])
                (summ / "cells" / f"soma_{t.soma}.swc").write_text(shifted)
                trees[t.soma] = shifted
            else:
                st["status"] = "no_cell"
        status.append(st)
    status = pd.DataFrame(status)
    status.to_csv(summ / "status.csv", index=False)
    if morph:
        pd.concat(morph).to_csv(summ / "morphometry.csv", index=False)
    if sholl:
        pd.concat(sholl).to_csv(summ / "sholl.csv", index=False)
    _summary_png(field_dir, trees, status)
    counts = status.status.value_counts().to_dict()
    log(f"collected {len(status)} tasks: {counts} -> {summ}")
    return status


def _summary_png(field_dir, trees: dict, status: pd.DataFrame):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    if not (Path(field_dir) / "mip.npy").exists():
        return
    meta = field_meta(field_dir)
    vx, vy, _ = meta["voxel_size_um"]
    mip = _mip_image(field_dir)
    fig, ax = plt.subplots(figsize=(10, 10))
    ax.imshow(mip, cmap="gray", extent=(0, mip.shape[1] * vx, mip.shape[0] * vy, 0), alpha=0.6)
    cmap = plt.get_cmap("tab20")
    for k, (soma, text) in enumerate(sorted(trees.items())):
        rows = np.array([[float(v) for v in ln.split()[:7]] for ln in text.splitlines()
                         if ln and not ln.startswith("#")])
        if not len(rows):
            continue
        idx = {int(r[0]): i for i, r in enumerate(rows)}
        segs = [(rows[idx[int(r[6])], 2:4], r[2:4]) for r in rows if int(r[6]) in idx]
        col = cmap(k % 20)
        for a, b in segs:
            ax.plot([a[0], b[0]], [a[1], b[1]], color=col, lw=0.4)
        ax.annotate(str(soma), rows[0, 2:4], color=col, fontsize=7)
    bad = status[status.status != "ok"]
    ax.set_title(f"{len(trees)} cells traced; not ok: {dict(bad.status.value_counts()) if len(bad) else 0}",
                 fontsize=9)
    fig.savefig(Path(field_dir) / "summary" / "overview_cells.png", dpi=150, bbox_inches="tight")
    plt.close(fig)


# --------------------------------------------------------------------------------------------
# Cut boxes for hand tracing / labelling
# --------------------------------------------------------------------------------------------
def cut_box(field_dir, cfg: dict, soma: int | None = None, box=None, radius_um: float | None = None,
            out_dir=None, log=print) -> Path:
    """Write a calibrated ImageJ TIFF (+ _somas.tif and .json with the offset) for labelling.

    Either `soma` (box of +-radius_um around it, default field.box_radius_um) or
    `box` = (z0, z1, y0, y1, x0, x1) in field.zarr voxels. SNT / napari / ilastik read these TIFFs;
    traces saved in um against them line up with run-task output for the same box.
    """
    import zarr

    from . import io as rio

    field_dir = Path(field_dir)
    meta = field_meta(field_dir)
    vx, vy, vz = meta["voxel_size_um"]
    nz, ny, nx = meta["shape_zyx"]
    ch = cfg["field"]["channel"]
    z0v, z1v = meta["channels"][str(ch)]["z_valid"]
    if soma is not None:
        s = pd.read_csv(field_dir / "somas.csv").set_index("label").loc[soma]
        r = radius_um or cfg["field"]["box_radius_um"]
        ry, rx = int(round(r / vy)), int(round(r / vx))
        box = (z0v, z1v, max(0, int(s.y) - ry), min(ny, int(s.y) + ry + 1),
               max(0, int(s.x) - rx), min(nx, int(s.x) + rx + 1))
        name = f"{field_dir.name}_s{soma:04d}"
    else:
        name = f"{field_dir.name}_z{box[0]}_y{box[2]}_x{box[4]}"
    z0, z1, y0, y1, x0, x1 = (int(v) for v in box)
    out = Path(out_dir) if out_dir else field_dir / "labelling"
    out.mkdir(parents=True, exist_ok=True)
    root = zarr.open_group(field_dir / ZARR, mode="r")
    sl = (slice(z0, z1), slice(y0, y1), slice(x0, x1))
    vox = meta["voxel_size_um"]
    rio.write_tiff(out / f"{name}.tif", np.asarray(root[f"ch{ch}"][sl]), voxel_xyz=vox)
    if "somas" in root:
        rio.write_tiff(out / f"{name}_somas.tif", np.asarray(root["somas"][sl]).astype(np.uint16), voxel_xyz=vox)
    (out / f"{name}.json").write_text(json.dumps({
        "field": field_dir.name, "source": meta["source"], "box_zyx": [[z0, z1], [y0, y1], [x0, x1]],
        "offset_xyz_um": [x0 * vx, y0 * vy, z0 * vz], "voxel_size_um": vox, "soma": soma}, indent=2))
    log(f"wrote {out / name}.tif  shape {(z1 - z0, y1 - y0, x1 - x0)}  "
        f"({(z1 - z0) * (y1 - y0) * (x1 - x0) * 2 / 1e9:.2f} GB)")
    return out / f"{name}.tif"
