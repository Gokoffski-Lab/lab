"""Cut a sub-volume out of a big Imaris file and make soma labels for rgc-skel.

Writes <out>/<name>.tif (one channel, ImageJ, calibrated) and <out>/<name>_somas.tif.
Somata are found classically (no Cellpose) with rgcskel.somadetect, the same detector the
whole-field mode (`rgcskel somata`) uses tile by tile.

    python scripts/prep_crop.py big.ims -o data/crops --name crop01 \
        --level 1 --channel 2 --y 1848 2648 --x 464 1264
"""
from __future__ import annotations

import argparse
from pathlib import Path

import h5py
import numpy as np
import tifffile
from scipy import ndimage as ndi

from rgcskel import somadetect


def _attr(group, name):
    raw = group.attrs[name]
    return b"".join(raw).decode() if raw.dtype.kind == "S" else str(raw)


def read_crop(path, level, channel, ys, xs, zs=None):
    with h5py.File(path, "r") as f:
        info = f["DataSetInfo/Image"]
        n = [int(_attr(info, k)) for k in ("X", "Y", "Z")]
        ext = [(float(_attr(info, f"ExtMin{i}")), float(_attr(info, f"ExtMax{i}"))) for i in range(3)]
        vox0 = [(hi - lo) / k for (lo, hi), k in zip(ext, n)]
        d = f[f"DataSet/ResolutionLevel {level}/TimePoint 0/Channel {channel}/Data"]
        d0 = f[f"DataSet/ResolutionLevel 0/TimePoint 0/Channel {channel}/Data"]
        # per-axis downsampling factor of this level (Imaris halves only some axes)
        fac = [round(d0.shape[i] / d.shape[i]) for i in range(3)]  # z, y, x
        nz = int(np.ceil(n[2] / fac[0]))
        z0, z1 = zs if zs else (0, nz)
        arr = np.asarray(d[z0:z1, ys[0]:ys[1], xs[0]:xs[1]])
    vox_xyz = (vox0[0] * fac[2], vox0[1] * fac[1], vox0[2] * fac[0])
    return arr, vox_xyz


def soma_labels(img, vox_xyz, open_um=2.5, thr=None, min_um3=150, max_um3=6000, sigma_um=0.6):
    lab, thr = somadetect.detect(img, vox_xyz[::-1], thr=thr, open_um=open_um, min_um3=min_um3,
                                 max_um3=max_um3, sigma_um=sigma_um)
    return lab.astype(np.uint16), thr


def grow_somata(lab, img, vox_xyz, grow_xy_um=4.0, grow_z_um=10.0, frac=0.15, sigma_um=0.8):
    vz = vox_xyz[::-1]
    sm = ndi.gaussian_filter(img.astype(np.float32), [sigma_um / v for v in vz])
    return somadetect.grow(lab, sm, vz, float(np.median(sm)), grow_xy_um=grow_xy_um,
                           grow_z_um=grow_z_um, grow_frac=frac)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ims", type=Path)
    ap.add_argument("-o", "--out", type=Path, required=True)
    ap.add_argument("--name", required=True)
    ap.add_argument("--level", type=int, default=1)
    ap.add_argument("--channel", type=int, default=2)
    ap.add_argument("--y", type=int, nargs=2, required=True)
    ap.add_argument("--x", type=int, nargs=2, required=True)
    ap.add_argument("--z", type=int, nargs=2, default=None)
    ap.add_argument("--soma-open-um", type=float, default=2.5)
    ap.add_argument("--soma-thr", type=float, default=None)
    ap.add_argument("--soma-min-um3", type=float, default=150)
    ap.add_argument("--soma-grow", type=float, nargs=2, default=None, metavar=("XY_UM", "Z_UM"),
                    help="also write <name>_somas_grown.tif, somata grown into their glow")
    args = ap.parse_args()

    img, vox = read_crop(args.ims, args.level, args.channel, args.y, args.x, args.z)
    if args.z is None:
        # stitched/deconvolved .ims files carry zero or dimmed padding planes at both z ends;
        # they break background subtraction and the noise estimate, so trim them
        zm = img.reshape(img.shape[0], -1).mean(1)
        good = np.where(zm >= 0.9 * np.median(zm))[0]
        print(f"z planes kept {good[0]}..{good[-1]} of 0..{img.shape[0] - 1}")
        img = img[good[0]:good[-1] + 1]
    print(f"crop {img.shape} voxel xyz {tuple(round(v, 4) for v in vox)} um")
    args.out.mkdir(parents=True, exist_ok=True)
    meta = dict(resolution=(1 / vox[0], 1 / vox[1]), metadata={"spacing": vox[2], "unit": "um", "axes": "ZYX"})
    tifffile.imwrite(args.out / f"{args.name}.tif", img, imagej=True, **meta)
    lab, thr = soma_labels(img, vox, open_um=args.soma_open_um, thr=args.soma_thr,
                           min_um3=args.soma_min_um3)
    tifffile.imwrite(args.out / f"{args.name}_somas.tif", lab, imagej=True, **meta)
    print(f"somata: {int(lab.max())} (opened-image threshold {thr:.1f})")
    if args.soma_grow:
        g = grow_somata(lab, img, vox, *args.soma_grow)
        tifffile.imwrite(args.out / f"{args.name}_somas_grown.tif", g, imagej=True, **meta)
        v = float(np.prod(vox))
        print("grown volumes um3:", {int(l): (int((lab == l).sum() * v), int((g == l).sum() * v))
                                     for l in range(1, int(lab.max()) + 1)})


if __name__ == "__main__":
    main()
