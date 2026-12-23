"""Synthetic RGC field with known ground truth.

Three fake RGCs: soma in the ganglion cell layer, primary dendrites rising into a thin IPL
band, then branching in-plane. Cells 1 and 2 have overlapping arbors stratifying 1 um apart, so
their dendrites touch in the thresholded mask (the case E-Cut has to resolve).
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
from scipy import ndimage as ndi


def _grow(rng, soma_xyz, band_z, reach, n_primary=4):
    """Return SWC rows (id, type, x, y, z, r, parent) in micrometres."""
    rows = [(1, 1, *soma_xyz, 5.0, -1)]

    def add(p, parent, r):
        rows.append((len(rows) + 1, 3, *map(float, p), float(r), parent))
        return len(rows)

    def branch(start, parent_id, heading, depth, r):
        pos = np.array(start, float)
        pid = parent_id
        seg_len = rng.uniform(10, 18)
        steps = int(seg_len / 1.0)
        for _ in range(steps):
            heading += rng.normal(0, 0.08)
            pos = pos + np.array([np.cos(heading), np.sin(heading), 0.0])
            pos[2] += (band_z - pos[2]) * 0.25          # settle into the IPL band
            if np.hypot(*(pos[:2] - soma_xyz[:2])) > reach:
                return
            pid = add(pos, pid, r)
            r = max(0.3, r * 0.985)
        if depth < 4:
            for sgn in (-1, 1):
                branch(pos, pid, heading + sgn * rng.uniform(0.35, 0.7), depth + 1, r * 0.85)

    for k in range(n_primary):
        h = 2 * np.pi * k / n_primary + rng.uniform(-0.3, 0.3)
        start = np.array(soma_xyz) + np.array([4.5 * np.cos(h), 4.5 * np.sin(h), 1.0])
        branch(start, 1, h, 0, 0.9)
    return rows


def _paint(vol, rows, voxel_zyx, value):
    """Rasterize tube segments (sphere sweep) into a ZYX volume."""
    vz = np.asarray(voxel_zyx)
    by_id = {r[0]: r for r in rows}
    for r in rows:
        if r[6] == -1:
            continue
        p = by_id[r[6]]
        a = np.array((p[4], p[3], p[2]))   # SWC x, y, z -> z, y, x
        b = np.array((r[4], r[3], r[2]))
        n = max(2, int(np.linalg.norm(b - a) / 0.1))
        for t in np.linspace(0, 1, n):
            c = a + t * (b - a)
            rad = r[5]
            lo = np.maximum(((c - rad) / vz).astype(int), 0)
            hi = np.minimum(((c + rad) / vz).astype(int) + 2, vol.shape)
            if (hi <= lo).any():
                continue
            zz, yy, xx = np.ogrid[lo[0]:hi[0], lo[1]:hi[1], lo[2]:hi[2]]
            d2 = ((zz * vz[0] - c[0]) ** 2 + (yy * vz[1] - c[1]) ** 2 + (xx * vz[2] - c[2]) ** 2)
            sub = vol[lo[0]:hi[0], lo[1]:hi[1], lo[2]:hi[2]]
            sub[d2 <= rad ** 2] = value


def make_field(out_dir: str | Path, seed: int = 0, voxel_xyz=(0.3, 0.3, 0.6),
               size_um=(110.0, 110.0, 16.0)):
    """Write image.tif, image_somas.tif and gt_<label>.swc into out_dir. Returns paths."""
    import tifffile

    rng = np.random.default_rng(seed)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    vx, vy, vz = voxel_xyz
    shape = (int(size_um[2] / vz), int(size_um[1] / vy), int(size_um[0] / vx))
    voxel_zyx = (vz, vy, vx)

    cells = {1: ((38.0, 52.0, 4.0), 10.0, 36.0),
             2: ((70.0, 56.0, 4.0), 10.4, 36.0),
             3: ((55.0, 90.0, 4.0), 12.5, 18.0)}
    arbor = np.zeros(shape, np.float32)
    owner = np.zeros(shape, np.uint8)
    somas = np.zeros(shape, np.uint16)
    gt = {}
    for lab, (soma, band, reach) in cells.items():
        rows = _grow(rng, np.array(soma), band, reach)
        gt[lab] = rows
        tmp = np.zeros(shape, np.uint8)
        _paint(tmp, rows, voxel_zyx, 1)
        arbor[tmp > 0] = 1.0
        owner[tmp > 0] = lab
        zz, yy, xx = np.ogrid[:shape[0], :shape[1], :shape[2]]
        ball = ((zz * vz - soma[2]) ** 2 + (yy * vy - soma[1]) ** 2 + (xx * vx - soma[0]) ** 2) <= 5.0 ** 2
        somas[ball] = lab
        arbor[ball] = 1.6
        lines = ["# synthetic ground truth, um"] + [" ".join(str(v) for v in r) for r in rows]
        (out / f"gt_{lab}.swc").write_text("\n".join(lines) + "\n")

    img = ndi.gaussian_filter(arbor, (0.35 / vz, 0.15 / vy, 0.15 / vx))
    img = img + 0.08 + rng.normal(0, 0.04, shape).astype(np.float32)
    img = np.clip(img * 1000, 0, 65535).astype(np.uint16)
    meta = {"spacing": vz, "unit": "um", "axes": "ZYX"}
    tifffile.imwrite(out / "field.tif", img, imagej=True, resolution=(1 / vx, 1 / vy), metadata=meta)
    tifffile.imwrite(out / "field_somas.tif", somas, imagej=True, resolution=(1 / vx, 1 / vy), metadata=meta)
    return out / "field.tif", out / "field_somas.tif", {k: out / f"gt_{k}.swc" for k in gt}


if __name__ == "__main__":
    import sys
    print(make_field(sys.argv[1] if len(sys.argv) > 1 else "synthetic"))


def write_fake_ims(path, vol: np.ndarray, voxel_xyz, channel: int = 0, pad_z: int = 0):
    """Minimal Imaris-layout HDF5 (one resolution level) for testing the whole-field mode.

    pad_z dark planes are added at both z ends, like stitched/deconvolved Imaris exports.
    """
    import h5py

    if pad_z:
        dark = np.zeros((pad_z,) + vol.shape[1:], vol.dtype)
        vol = np.concatenate([dark, vol, dark])
    nz, ny, nx = vol.shape

    def put(g, k, v):
        g.attrs[k] = np.frombuffer(str(v).encode(), dtype="S1")

    with h5py.File(path, "w") as f:
        img = f.create_group("DataSetInfo/Image")
        for k, n in zip("XYZ", (nx, ny, nz)):
            put(img, k, n)
        for i, (n, v) in enumerate(zip((nx, ny, nz), voxel_xyz)):
            put(img, f"ExtMin{i}", 0.0)
            put(img, f"ExtMax{i}", n * v)
        put(f.create_group(f"DataSetInfo/Channel {channel}"), "Name", "RFP")
        g = f.create_group(f"DataSet/ResolutionLevel 0/TimePoint 0/Channel {channel}")
        for k, n in zip("XYZ", (nx, ny, nz)):
            put(g, f"ImageSize{k}", n)
        # Imaris pads stored arrays up to the chunk size
        data = np.zeros((nz + 3, ny + 5, nx + 7), vol.dtype)
        data[:nz, :ny, :nx] = vol
        g.create_dataset("Data", data=data, chunks=True)
    return path
