"""Mark each retina clover on its image: the optic nerve head (ONH) as a circle, the tip of each
petal as a point. The 12 sampling fields are drawn as you go, so you see where they will be.

    python scripts/mark_clover.py data                 # every image in the data folder
    python scripts/mark_clover.py data --sample 1001L  # one retina
    python scripts/mark_clover.py data --field-um 1000 # preview with 1 mm fields (pig)

One napari window per image, showing all channels combined (shrunk to about 2048 px, but all
positions are saved in pixels of the full image):

- **optic nerve head** (magenta circle): drag it onto the ONH; drag its corner handles to fit the
  rim (select mode, the arrow in the layer controls, or press 5 with the layer selected). The
  petals run from the rim, and no field reaches into the disc.
- **petal tips** (yellow points): one per petal, at the far edge of the tissue. Drag to move
  (select mode, press 3), add with the + tool (press 2), delete a selected point with Delete.
  A wedge or a piece of a clover can have 1-3 petals; a full clover has 4.
- **fields (preview)** (yellow boxes): where the fields will be; orange = less than 90% tissue.

Shift-S saves this retina's marks and opens the next image; Shift-R puts back the automatic
layout. Closing the window without Shift-S leaves the image unmarked (or as marked before).

The marks go to `<data>/clover_marks.csv`. The batch (`microsam_batch.py`, notebook) uses that file
by itself, so copy it along with the images (e.g. to HPC3). It is plain CSV: one row per image
with the ONH centre, its radius in micrometres and the petal tips in pixels.
"""
from __future__ import annotations

import argparse
import math
import sys
from datetime import datetime
from pathlib import Path

import numpy as np

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import clover  # noqa: E402
import microsam_batch as mb  # noqa: E402
import tiling  # noqa: E402

MARK_COLUMNS = ["sample", "image", "centre_x", "centre_y", "onh_radius_um", "petal_tips",
                "marked_by", "marked_at"]
DEFAULT_ONH_UM = 500.0               # starting radius of the circle; drag it to fit


# ---------------------------------------------------------------- marks file (no napari needed)
def read_marks(path) -> dict[tuple[str, str], dict]:
    return {(r["sample"], r["image"]): r for r in tiling.read_csv_rows(path)
            if r.get("sample") and r.get("image")}


def write_mark(path, row: dict) -> Path:
    """Add or replace the row of one image in the marks file."""
    path = Path(path)
    rows = [r for r in tiling.read_csv_rows(path) if (r["sample"], r["image"]) != (row["sample"], row["image"])]
    rows.append({c: row.get(c, "") for c in MARK_COLUMNS})
    rows.sort(key=lambda r: (r["sample"], r["image"]))
    return tiling.write_csv_rows(path, MARK_COLUMNS, rows)


def onh_from_ellipse(corners) -> tuple[float, float, float]:
    """(x, y, radius) in pixels from a napari ellipse (its 4 bounding-box corners as (y, x))."""
    c = np.asarray(corners, float)
    (y0, x0), (y1, x1) = c.min(axis=0), c.max(axis=0)
    return (x0 + x1) / 2, (y0 + y1) / 2, ((x1 - x0) + (y1 - y0)) / 4


def ellipse_from_onh(x: float, y: float, r: float) -> np.ndarray:
    return np.array([[y - r, x - r], [y - r, x + r], [y + r, x + r], [y + r, x - r]])


def tips_text(points_yx) -> str:
    return ";".join(f"{x:.0f},{y:.0f}" for y, x in np.asarray(points_yx, float).reshape(-1, 2))


def override_from_marks(x: float, y: float, r_px: float, tips_yx, um_per_px: float) -> dict:
    """A hand layout row (as `clover.plan_fields` takes it) from the marks on screen.

    Units: `x`, `y`, `r_px` and `tips_yx` (as (y, x)) are pixels of the FULL-resolution image (the
    window shows the shrunk image at `scale=f`, so napari's layer data are already full-res)."""
    return dict(centre_x=f"{x:.1f}", centre_y=f"{y:.1f}",
                onh_radius_um=f"{r_px * um_per_px:.0f}" if r_px > 0 else "",
                petal_tips=tips_text(tips_yx))


def starting_marks(saved: dict | None, auto_layout: dict, um_per_px: float):
    """(x, y, r_px, tips as (y, x)) to start from: the saved marks, else the automatic layout
    (petal tips where the tissue ends along each automatic petal axis)."""
    if saved and str(saved.get("centre_x", "")).strip():
        x, y = float(saved["centre_x"]), float(saved["centre_y"])
        r = (tiling._as_float(saved.get("onh_radius_um"), 0.0) or 0.0) / um_per_px
        tips = [(ty, tx) for tx, ty in clover._points(saved.get("petal_tips"))]
        return x, y, r or DEFAULT_ONH_UM / um_per_px, tips
    x, y = float(auto_layout["centre_x"]), float(auto_layout["centre_y"])
    tips = []
    for a, reach_um in zip(clover._angles(auto_layout["petal_angles"]),
                           clover._angles(auto_layout["petal_radius_um"])):
        dx, dy = clover._direction(a)
        d = reach_um / um_per_px
        tips.append((y + dy * d, x + dx * d))
    return x, y, DEFAULT_ONH_UM / um_per_px, tips


def load_image(info: dict, max_px: int = 2048):
    """All channels of one image combined and shrunk: (small, f, (h, w), um_per_px)."""
    (src,) = mb.sources_from_survey([info])
    n = tiling._as_int(info.get("channels"), 1) or 1
    um = None

    def planes():
        nonlocal um
        for c in range(1, n + 1):
            p, u = mb.read_plane(src, c)
            um = um or u
            yield p
    small, f = clover.combine_channels(planes(), max_px=max_px)
    h, w = int(info["height_px"]), int(info["width_px"])
    return small, f, (h, w), um


def preview(shape, um_per_px: float, shrunk, override: dict | None, field_um: float,
            per_petal: int = 3, sample: str = "", image: str = ""):
    """The layout and fields `plan_fields` would give for these marks (no full image needed)."""
    plane = np.broadcast_to(np.zeros((), np.uint8), shape)       # only its shape is used
    return clover.plan_fields(plane, um_per_px, sample, image, field_um, per_petal,
                              override=override, shrunk=shrunk)


# ---------------------------------------------------------------- the window
def mark_image(info: dict, marks_path: Path, args, position: str) -> str:
    """Open one image. Returns "next" (saved), "back", "quit" or "closed"."""
    import napari
    from magicgui.widgets import Container, Label, PushButton

    small, f, shape, um = load_image(info)
    um = um or args.default_um_per_px
    sample, image = info["sample"], info["image"]
    auto, _, _ = preview(shape, um, (small, f), None, args.field_um, args.per_petal, sample, image)
    saved = read_marks(marks_path).get((sample, image))
    x, y, r, tips = starting_marks(saved, auto, um)

    viewer = napari.Viewer(title=f"Mark clover: {sample} {image} ({position})")
    lo, hi = np.percentile(small[small > 0] if (small > 0).any() else small, (1, 99.5))
    viewer.add_image(small, scale=(f, f), name="retina (all channels)", contrast_limits=(lo, hi))
    width = max(2.0, f * 1.5)
    onh = viewer.add_shapes([ellipse_from_onh(x, y, r)], shape_type="ellipse", name="optic nerve head",
                            edge_color="magenta", face_color="transparent", edge_width=width)
    pts = viewer.add_points(np.array(tips).reshape(-1, 2), name="petal tips", size=f * 20,
                            face_color="yellow", border_color="black")
    boxes = viewer.add_shapes(name="fields (preview)", edge_color="yellow", face_color="transparent",
                              edge_width=width)
    boxes.editable = False
    status = Label(value="")
    state = {"result": "closed"}

    def marks():
        if len(onh.data) == 0:
            return None
        cx, cy, rr = onh_from_ellipse(onh.data[-1])
        return override_from_marks(cx, cy, rr, pts.data, um)

    def refresh(*_):
        ov = marks()
        if ov is None or len(pts.data) == 0:
            status.value = "Draw a circle on the optic nerve head and put a point on each petal tip."
            return
        try:
            lay, fields, _ = preview(shape, um, (small, f), ov, args.field_um, args.per_petal, sample, image)
        except Exception as e:                                    # keep the window usable
            status.value = f"Could not place fields: {e}"
            return
        rects, colours, names = [], [], []
        for fd in fields:
            y0, x0, y1, x1 = fd["y0"], fd["x0"], fd["y1"], fd["x1"]
            rects.append(np.array([[y0, x0], [y0, x1], [y1, x1], [y1, x0]], float))
            ok = fd["tissue_fraction"] >= 0.9
            colours.append("yellow" if ok else "orange")
            names.append(fd["field"])
        boxes.data = []
        if rects:
            boxes.add_rectangles(rects, edge_color=colours)
            boxes.text = {"string": names, "color": "yellow", "size": 12, "anchor": "upper_left"}
        low = [fd["field"] for fd in fields if fd["tissue_fraction"] < 0.9]
        n = len(pts.data)
        status.value = (f"{n} petal{'s' if n != 1 else ''}, {len(fields)} fields of "
                        f"{args.field_um:.0f} um, ONH radius {ov['onh_radius_um'] or 0} um"
                        + (f"\nLess than 90% tissue: {', '.join(low)}" if low else "")
                        + ("\nA full clover has 4 petals." if n not in (1, 2, 3, 4) else ""))

    def save_next(*_):
        ov = marks()
        if ov is None or len(pts.data) == 0:
            status.value = "Nothing to save: mark the optic nerve head and at least one petal tip."
            return
        write_mark(marks_path, dict(sample=sample, image=image, **ov, marked_by=args.who,
                                    marked_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        state["result"] = "next"
        viewer.close()

    def reset(*_):
        ax, ay, ar, at = starting_marks(None, auto, um)
        onh.data = [ellipse_from_onh(ax, ay, ar)]
        onh.shape_type = ["ellipse"]
        pts.data = np.array(at).reshape(-1, 2)
        refresh()

    def back(*_):
        state["result"] = "back"
        viewer.close()

    def quit_(*_):
        state["result"] = "quit"
        viewer.close()

    for layer in (onh, pts):
        layer.events.data.connect(refresh)
    widgets = []
    for text, fn in (("Save and next image  [Shift-S]", save_next),
                     ("Back to automatic  [Shift-R]", reset),
                     ("Previous image", back), ("Quit", quit_)):
        b = PushButton(text=text)
        b.changed.connect(fn)
        widgets.append(b)
    help_ = Label(value="Magenta circle: drag onto the ONH, fit it with the corner handles.\n"
                        "Yellow points: one per petal tip; drag to move, + to add, Delete to remove.")
    viewer.window.add_dock_widget(Container(widgets=[help_, status, *widgets]), name="Clover", area="right")
    viewer.bind_key("Shift-S", lambda v: save_next(), overwrite=True)
    viewer.bind_key("Shift-R", lambda v: reset(), overwrite=True)
    viewer.layers.selection.active = pts
    refresh()
    napari.run()
    return state["result"]


def main(argv=None):
    p = argparse.ArgumentParser(description="Mark the optic nerve head and petal tips of each clover.")
    p.add_argument("data", help="the images folder (one sub-folder per retina)")
    p.add_argument("--sample", help="only this retina")
    p.add_argument("--image", help="only this image")
    p.add_argument("--field-um", type=float, default=clover.FIELD_UM,
                   help="side of a field for the preview (382 = rat 20x field; e.g. 1000 for pig)")
    p.add_argument("--per-petal", type=int, default=3)
    p.add_argument("--channel", type=int, default=1, help="only used to check the images")
    p.add_argument("--default-um-per-px", type=float, default=mb.Settings.default_um_per_px)
    p.add_argument("--who", default="", help="your initials, saved with the marks")
    p.add_argument("--redo", action="store_true", help="also open images that are marked already")
    args = p.parse_args(argv)
    data = Path(args.data).expanduser().resolve()
    marks_path = data / mb.MARKS_FILE
    rows = [r for r in mb.survey(data, mb.Settings(channel=args.channel))
            if not r["problem"] and (not args.sample or r["sample"] == args.sample)
            and (not args.image or r["image"] == args.image)]
    done = read_marks(marks_path)
    todo = [r for r in rows if args.redo or args.sample or args.image or (r["sample"], r["image"]) not in done]
    if not todo:
        print(f"Every image is marked ({marks_path}). Use --redo to look again.")
        return
    i = 0
    while 0 <= i < len(todo):
        result = mark_image(todo[i], marks_path, args, f"{i + 1} of {len(todo)}")
        if result in ("quit", "closed"):
            break
        i += -1 if result == "back" else 1
    print(f"Marks: {marks_path}")


if __name__ == "__main__":
    main()
