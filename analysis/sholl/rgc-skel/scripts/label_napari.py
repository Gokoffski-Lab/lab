"""Paint sparse training/scoring labels ("scribbles") on a box cut with `rgcskel cut`.

    python scripts/label_napari.py fields/f01/labelling/f01_s0007.tif

Opens the image at its real voxel size (so z is not squashed), the soma labels if present, and a
`scribbles` labels layer saved as <image stem>_scribbles.tif (uint8, same shape as the image; ilastik
can import it as labels, nnU-Net reads 0 as "ignore" if mapped). Press Shift-S to save; it also saves
when the window closes. Unpainted voxels (0) mean "not labelled", never "background".

Classes (brush value -> meaning):
  1 dendrite         on dendrites, including the dim gaps between beads of one dendrite
  2 background       empty space, and especially haze between nearby dendrites
  3 soma glow        halo around somata and the ringing copies ~8 um above/below bright somata
  4 axon             the axon (thicker, unbranched, heads for the optic nerve head)
  5 other cell/junk  debris, blood-vessel autofluorescence, other labelled structures
"""
from __future__ import annotations

import argparse
from pathlib import Path

import napari
import numpy as np
import tifffile
from napari.utils.colormaps import DirectLabelColormap

CLASSES = {1: ("dendrite", "#00ff66"), 2: ("background", "#3399ff"), 3: ("soma glow / ringing", "#ff9900"),
           4: ("axon", "#ff33cc"), 5: ("other / junk", "#ffff00")}


def _scale(path: Path):
    with tifffile.TiffFile(path) as tf:
        page = tf.pages[0]
        xr, yr = page.tags["XResolution"].value, page.tags["YResolution"].value
        vz = float((tf.imagej_metadata or {}).get("spacing", 1.0))
        return (vz, yr[1] / yr[0], xr[1] / xr[0])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image", type=Path)
    ap.add_argument("--contrast", type=float, nargs=2, default=None, help="display range, e.g. 100 180")
    args = ap.parse_args()

    img = tifffile.imread(args.image)
    scale = _scale(args.image)
    out = args.image.with_name(args.image.stem + "_scribbles.tif")
    scrib = tifffile.imread(out) if out.exists() else np.zeros(img.shape, np.uint8)

    v = napari.Viewer(title=f"{args.image.name}  (Shift-S saves {out.name})")
    lo, hi = args.contrast or np.percentile(img[:, ::4, ::4], (50, 99.9))
    v.add_image(img, name="image", scale=scale, contrast_limits=(lo, hi), colormap="gray")
    somas = args.image.with_name(args.image.stem + "_somas.tif")
    if somas.exists():
        v.add_labels(tifffile.imread(somas), name="somas (detected)", scale=scale, opacity=0.25,
                     visible=False)
    cmap = DirectLabelColormap(color_dict={None: "transparent", 0: "transparent",
                                           **{k: c for k, (_, c) in CLASSES.items()}})
    lab = v.add_labels(scrib, name="scribbles", scale=scale, colormap=cmap, opacity=0.7)
    lab.brush_size = 3
    lab.selected_label = 1
    lab.mode = "paint"
    lab.n_edit_dimensions = 2          # paint on the displayed plane only

    def save(_=None):
        tifffile.imwrite(out, np.asarray(lab.data, np.uint8), imagej=True,
                         resolution=(1 / scale[2], 1 / scale[1]),
                         metadata={"spacing": scale[0], "unit": "um", "axes": "ZYX"})
        counts = np.bincount(np.asarray(lab.data).ravel(), minlength=6)[1:6]
        v.status = f"saved {out.name}: " + ", ".join(f"{CLASSES[k][0]} {n}" for k, n in zip(CLASSES, counts))
        print(v.status)

    v.bind_key("Shift-S", save, overwrite=True)
    print("classes:", {k: n for k, (n, _) in CLASSES.items()})
    napari.run()
    save()


if __name__ == "__main__":
    main()
