"""Image I/O: TIFF (ImageJ / OME) and Imaris .ims, always returned as a ZYX array."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import tifffile


def _ims_attr(group, name):
    """Imaris stores attributes as arrays of single bytes; join them into a string."""
    raw = group.attrs[name]
    return b"".join(raw).decode() if raw.dtype.kind == "S" else str(raw)


def read_ims(path: str | Path, channel: int = 0, resolution_level: int = 0):
    """Read one channel of an Imaris .ims file. Returns (zyx array, voxel (x, y, z) um or None)."""
    import h5py  # optional dependency

    with h5py.File(path, "r") as f:
        info = f["DataSetInfo/Image"]
        nx, ny, nz = (int(_ims_attr(info, k)) for k in ("X", "Y", "Z"))
        data = f[f"DataSet/ResolutionLevel {resolution_level}/TimePoint 0/Channel {channel}/Data"]
        arr = np.asarray(data[:nz, :ny, :nx])  # stored padded; crop to the real size
        try:
            ext_min = [float(_ims_attr(info, f"ExtMin{i}")) for i in range(3)]
            ext_max = [float(_ims_attr(info, f"ExtMax{i}")) for i in range(3)]
            vox = tuple((hi - lo) / n for lo, hi, n in zip(ext_min, ext_max, (nx, ny, nz)))
        except KeyError:
            vox = None
    return arr, vox


def read_tiff(path: str | Path, channel: int | None = None):
    """Read a 3D (or 3D + channel) TIFF. Returns (zyx array, voxel (x, y, z) um or None)."""
    with tifffile.TiffFile(path) as tf:
        series = tf.series[0]
        arr = series.asarray()
        axes = series.axes.upper()
        vox = None
        ij = tf.imagej_metadata or {}
        try:
            page = tf.pages[0]
            xres = page.tags["XResolution"].value
            yres = page.tags["YResolution"].value
            vx = xres[1] / xres[0]
            vy = yres[1] / yres[0]
            vz = float(ij.get("spacing", 0)) or None
            if vz:
                vox = (vx, vy, vz)
        except KeyError:
            pass
    # bring to Z, Y, X (dropping a channel axis if present)
    if "C" in axes:
        if channel is None:
            raise ValueError(f"{path} has a channel axis; set input.channel in the config")
        arr = np.take(arr, channel, axis=axes.index("C"))
        axes = axes.replace("C", "")
    if "T" in axes:
        arr = np.take(arr, 0, axis=axes.index("T"))
        axes = axes.replace("T", "")
    if axes in ("YX",):
        arr = arr[None]
        axes = "ZYX"
    if axes != "ZYX":
        raise ValueError(f"Unsupported axes {axes!r} in {path}; expected ZYX (+C)")
    return arr, vox


def read_image(path: str | Path, channel: int | None = None):
    path = Path(path)
    if path.suffix.lower() == ".ims":
        return read_ims(path, channel=channel or 0)
    return read_tiff(path, channel=channel)


def write_tiff(path: str | Path, arr: np.ndarray, voxel_xyz=None):
    """Write a ZYX array as an ImageJ TIFF with calibration in micrometres."""
    kwargs = {}
    if voxel_xyz is not None:
        vx, vy, vz = voxel_xyz
        kwargs = dict(resolution=(1 / vx, 1 / vy), metadata={"spacing": vz, "unit": "um", "axes": "ZYX"})
    if arr.dtype == bool:
        arr = arr.astype(np.uint8) * 255
    tifffile.imwrite(path, arr, imagej=True, **kwargs)


def find_companion(image_path: Path, suffix: str) -> Path | None:
    """Find <stem><suffix>.tif(f) next to an image."""
    for ext in (".tif", ".tiff"):
        p = image_path.with_name(image_path.stem + suffix + ext)
        if p.exists():
            return p
    return None
