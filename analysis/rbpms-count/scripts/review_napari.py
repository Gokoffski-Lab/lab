"""Review micro-SAM tiles in napari, one tile at a time: cell counts, outlines and an area check.
See `review.py` for the workflow.

    conda activate rbpms-microsam
    python scripts/review_napari.py output-microsam/<run> --reviewer WL

1. COUNT AND OUTLINES. The window shows one 2048 px tile plus its margin:
- **cells**: the cells that will be counted and measured. This is what gets saved. Magenta =
  micro-SAM's cells; cyan = outlines to look at (large, ragged, or perhaps two cells).
- **dim objects** and **background** (hidden): objects the batch run left out. Tick the eye to see
  them; Shift-A takes the one under the mouse as a cell.
- **neighbours** (grey, not editable): cells that belong to the next tile.
- **counting area** (white box): only cells whose centre lies inside it are counted for this tile.
  In a sampling-fields run this is the sampling field.
- **towards centre (ONH)** (yellow line, sampling-fields runs only): points from the middle of the
  field towards the clover centre, labelled with the distance.

Keys (also buttons on the left); the mouse pointer picks the cell:
- Shift-F  go to the next cyan outline
- Shift-R  redraw: micro-SAM outlines the cell under the mouse again. For two merged cells, press
           it on one cell and then on the other. Also adds a missed cell
- Shift-D  draw a cell by hand (click around it, double-click to finish)
- Shift-W  split an outline at its brightness valleys
- Shift-X  delete the cell
- Shift-A  take a hidden (dim or background) object as a cell
- Shift-Z  undo
- Shift-N  save and go on

2. AREA CHECK. Then a few random cells of the tile are traced by hand, without showing their
outline, to measure how accurate the areas are (`--check 0` turns it off).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import review as rv  # noqa: E402
import run_card  # noqa: E402
from refine import ClickSegmenter  # noqa: E402
import models  # noqa: E402


def _colours(layer, colour: str, special: dict | None = None, contour: int = 2):
    """Draw every object of a labels layer as an outline in one colour, except `special` labels."""
    from napari.utils.colormaps import DirectLabelColormap
    layer.colormap = DirectLabelColormap(color_dict={None: colour, 0: "transparent", **(special or {})})
    layer.contour = contour


def _run_name(rdir: Path) -> str:
    """Which run this is, shown in the window title: "output-microsam/hvit_b_cells_ais"."""
    run = Path(rdir).resolve().parent
    return f"{run.parent.name}/{run.name}"


def _run_model(rdir: Path) -> str:
    return rv.run_settings(rdir).get("model") or "hvit_b_cells"


def _run_checkpoint(rdir: Path):
    """The fine-tuned model the run used, if it can be found here (else micro-SAM's own, with a note)."""
    name = rv.run_settings(rdir).get("checkpoint")
    if not name:
        return None
    try:
        models.resolve(name)
        return name
    except (FileNotFoundError, ValueError) as e:
        print(f"Shift-R uses micro-SAM's own model: the run's model is not here ({e})")
        return None


def _dock(viewer, status, buttons, name: str, hide=("dockLayerControls",)):
    """Our panel in the left column; `hide` napari panels so the image keeps the room (the Window
    menu and the icons at the bottom left bring them back)."""
    from magicgui.widgets import Container, PushButton
    widgets = []
    for text, key, fn in buttons:
        b = PushButton(text=f"{text}  [{key}]" if key else text)
        b.changed.connect(lambda *_, fn=fn: fn())
        widgets.append(b)
        if key:
            viewer.bind_key(key, lambda v, fn=fn: fn(), overwrite=True)
    viewer.window.add_dock_widget(Container(widgets=[status, *widgets]), name=name, area="left")
    try:                                                 # looks only: napari may rename these
        status.native.setWordWrap(True)
        status.native.setMinimumHeight(95)
        for panel in hide:
            getattr(viewer.window._qt_viewer, panel).setVisible(False)
    except AttributeError:
        pass


# ---------------------------------------------------------------- 1. count and outlines
def review_tile(rdir: Path, code: str, args, position: str) -> str:
    """Open one tile. Returns "next" (saved, go on), "quit" or "closed" (window closed)."""
    import napari
    from magicgui.widgets import Label

    t = rv.load_tile(rdir, code)
    opened, again, image = rv._now(), t["corrected"] is not None, t["image"]
    start = (t["corrected"] if again else rv.start_labels(t)).astype(np.uint32)
    diam = rv.cell_diameter_px(t["um_per_px"], cells=t["cells"])
    flags = {} if again else rv.tile_flags(t, start, diam)

    viewer = napari.Viewer(title=f"{_run_name(rdir)} | RGC review {code} ({position}){'  - reviewed before' if again else ''}")
    viewer.add_image(image, name="image")
    hidden = []
    for key, name, colour in (("background", "background", "orange"), ("dim", "dim objects", "yellow")):
        layer = viewer.add_labels(t[key].copy(), name=name, visible=False)
        _colours(layer, colour)
        hidden.append(layer)
    nb = viewer.add_labels(t["neighbours"], name="neighbours", opacity=0.5)
    _colours(nb, "gray")
    nb.editable = False
    y0, x0, y1, x1 = t["core"]
    viewer.add_shapes([np.array([[y0, x0], [y1, x1]])], shape_type="rectangle", name="counting area",
                      edge_color="white", face_color="transparent", edge_width=3, opacity=0.6)
    cells = viewer.add_labels(start, name="cells")
    mark = rv.centre_marker(t["queue"])           # fields runs: which way is the clover centre
    if mark:
        viewer.add_shapes([np.array([mark["start"], mark["end"]])], shape_type="line",
                          name="towards centre (ONH)", edge_color="#ffd400", edge_width=4,
                          text={"string": [mark["label"]], "color": "#ffd400", "size": 14})
    viewer.layers.selection.active = cells
    state, undo, status = {"result": "closed", "at": None}, [], Label(value="")

    def refresh(msg: str = ""):
        present = set(np.unique(cells.data).tolist())
        for lid in [i for i in flags if i not in present]:         # changed, so looked at
            del flags[lid]
        _colours(cells, "magenta", {lid: "cyan" for lid in flags})
        for layer in (cells, *hidden):
            layer.refresh()
        n = len(rv.owned(np.asarray(cells.data), t["tile"]))
        status.value = f"{n} cells, {len(flags)} outlines to look at" + (f"\n{msg}" if msg else "")

    def remember():
        undo.append((np.asarray(cells.data).copy(), dict(flags)))
        del undo[:-15]

    def pointer():
        return viewer.cursor.position[-2:]

    def under(layers):
        for layer in layers:
            lid = rv.object_at(layer.data, *pointer())
            if lid:
                return layer, lid
        return None, 0

    def next_flag():
        if state["at"] in flags:                                   # seen and left as it is: fine
            del flags[state["at"]]
        if not flags:
            state["at"] = None
            return refresh("No cyan outlines left. Scan the tile for missed cells, then save.")
        pos = _centres(flags)
        here = np.array(viewer.camera.center[-2:]) if state["at"] else np.array([y0, x0], float)
        lid = min(pos, key=lambda i: ((pos[i] - here) ** 2).sum())
        state["at"], why = lid, flags[lid]
        viewer.camera.center, viewer.camera.zoom = tuple(pos[lid]), 5
        refresh(f"Look at this one: {why}. Fine as it is? Shift-F goes on.")

    def _centres(ids):
        from scipy import ndimage as ndi
        ids = list(ids)
        return dict(zip(ids, np.array(ndi.center_of_mass(cells.data > 0, cells.data, ids))))

    def redraw():
        if args.segment is None:
            return refresh("micro-SAM is off (--no-sam). Use Shift-D or Shift-W.")
        y, x = pointer()
        status.value = "micro-SAM is working..."
        data = np.asarray(cells.data).copy()
        try:
            new, note = rv.redraw_object(image, data, y, x, diam, lambda p, c: args.segment(image, p, c))
        except Exception as e:
            print(f"micro-SAM failed: {type(e).__name__}: {e}", file=sys.stderr)
            return refresh(f"micro-SAM failed ({type(e).__name__}). Draw it with Shift-D.")
        if not new:
            return refresh("No clear cell there. Point at its centre, or draw it with Shift-D.")
        remember()
        cells.data = data
        refresh("Redrawn. The rest of the old outline holds another cell: press Shift-R on it too." if note == "more" else
                "CHECK: this outline may still hold two cells. If so: Shift-X, then Shift-D around each." if note == "both" else
                "Redrawn. Not right? Shift-Z, then draw it with Shift-D.")

    def draw():
        remember()
        cells.selected_label = int(cells.data.max()) + 1
        cells.mode = "polygon"
        viewer.layers.selection.active = cells
        refresh("Click around one cell, double-click to finish. Delete a wrong outline first (Shift-X).")

    def accept():
        layer, lid = under([l for l in hidden if l.visible])
        if layer is None:
            return refresh("Tick the eye of 'dim objects' or 'background', then point at an object.")
        remember()
        rv.move_object(layer.data, cells.data, lid)
        refresh("Added as one cell.")

    def split():
        _, lid = under([cells])
        if not lid:
            return refresh("Point at a cell outline to split it.")
        pieces = rv.split_object(image, cells.data == lid, diam)
        if pieces.max() < 2:
            return refresh("No valley found. Try Shift-R on each cell, or draw them with Shift-D.")
        remember()
        rv.delete_object(cells.data, lid)
        refresh(f"Split into {len(rv.add_pieces(cells.data, pieces))} cells. Check them.")

    def delete():
        _, lid = under([cells])
        if not lid:
            return refresh("No cell under the mouse.")
        remember()
        rv.delete_object(cells.data, lid)
        refresh("Deleted.")

    def undo_last():
        if not undo:
            return refresh("Nothing to undo.")
        data, old = undo.pop()
        flags.clear()
        flags.update(old)
        cells.data = data
        refresh("Undone.")

    def save(result=None):
        row = rv.save_review(rdir, code, np.asarray(cells.data), args.reviewer, opened, undecided=len(flags))
        run_card.refresh(rdir.parent)
        refresh(f"Saved: {row['final_cells']} cells ({row['added']} added, {row['removed']} removed).")
        if result:
            state["result"] = result
            viewer.close()

    _dock(viewer, status, [
        ("Next outline to look at", "Shift-F", next_flag), ("Redraw with micro-SAM", "Shift-R", redraw),
        ("Draw by hand", "Shift-D", draw), ("Split", "Shift-W", split), ("Delete", "Shift-X", delete),
        ("Take a hidden object", "Shift-A", accept), ("Undo", "Shift-Z", undo_last),
        ("Save", None, save), ("Save and go on", "Shift-N", lambda: save("next")),
        ("Save and quit", None, lambda: save("quit"))], "RGC review")
    cells.events.paint.connect(lambda e: refresh())                # napari's own brush and polygon
    refresh("Start with Shift-F.")
    if args.on_open:
        args.on_open(viewer)
    napari.run()
    return state["result"]


# ---------------------------------------------------------------- 2. area check
def area_check(rdir: Path, code: str, spots, args, round_: int = 1) -> str:
    """Trace the cells at `spots` by hand, outlines hidden. Returns "next", "quit" or "closed"."""
    import napari
    from magicgui.widgets import Label

    image = rv.load_tile(rdir, code)["image"]
    rows, state, status = [], {"i": 0, "result": "closed"}, Label(value="")
    before = rv.read_checks(rdir)
    viewer = napari.Viewer(title=f"Area check {code}")
    viewer.add_image(image, name="image", contrast_limits=(0, 255))
    dot = viewer.add_points(np.zeros((0, 2)), name="this cell", size=3, face_color="yellow")
    trace = viewer.add_shapes(name="hand trace", edge_color="lime", face_color="transparent", edge_width=0.5)

    def show(msg: str = ""):
        if state["i"] >= len(spots):
            state["result"] = "next"
            return viewer.close()
        y, x = spots[state["i"]]
        dot.data = np.array([[y, x]])
        trace.data = []
        viewer.layers.selection.active = trace
        trace.mode = "add_polygon_lasso"
        viewer.camera.center, viewer.camera.zoom = (y, x), 8       # the same scale for every cell
        status.value = (f"Cell {state['i'] + 1} of {len(spots)}\nDraw around the cell with the yellow dot,\n"
                        "at the edge YOU see." + (f"\n{msg}" if msg else ""))

    def record(result: str, outline: str = "", px=""):
        y, x = spots[state["i"]]
        rows.append(dict(code=code, round=round_, reviewer=args.reviewer, saved_at=rv._now(), y=y, x=x,
                         status=result, hand_px=px, outline=outline))
        rv.write_checks(rdir, before + rows)
        state["i"] += 1
        show()

    def save():
        if not len(trace.data):
            return show("Nothing drawn yet.")
        yx = np.asarray(trace.data[-1])[:, -2:]
        text = ";".join(f"{a:.2f} {b:.2f}" for a, b in yx)
        mask = rv.outline_mask(text, image.shape)
        y, x = spots[state["i"]]
        if not mask[int(y), int(x)]:
            return show("That outline does not hold the yellow dot. Try again.")
        record("traced", text, int(mask.sum()))

    def back():
        if rows:
            rows.pop()
            rv.write_checks(rdir, before + rows)
            state["i"] -= 1
        show()

    def stop():
        state["result"] = "quit"
        viewer.close()

    _dock(viewer, status, [("Save trace", "Shift-N", save), ("Can't judge", "Shift-J", lambda: record("skipped")),
                           ("Draw again", "Shift-X", show), ("Back one", "Shift-Z", back), ("Stop", None, stop)],
          "Area check", hide=("dockLayerControls", "dockLayerList"))
    show()
    if args.on_open:
        args.on_open(viewer)
    napari.run()
    return state["result"]


def main(argv=None):
    p = argparse.ArgumentParser(description="Review micro-SAM tiles in napari.")
    p.add_argument("run", help="the run folder (or its review/ folder)")
    p.add_argument("--reviewer", required=True, help="your initials, written in the review log")
    p.add_argument("--code", help="open this tile (e.g. T0007) instead of the next unreviewed one")
    p.add_argument("--check", type=int, default=None,
                   help="cells to trace for the area check (default 15 per tile, 4 per small field; 0 = none)")
    p.add_argument("--repeat-check", action="store_true",
                   help=f"only trace {rv.REPEAT_CELLS} checked cells a second time (another day or person)")
    p.add_argument("--no-sam", action="store_true", help="without micro-SAM (Shift-R off)")
    p.add_argument("--model", default=None, help="micro-SAM model (default: the batch run's)")
    p.add_argument("--checkpoint", default=None,
                   help="a fine-tuned model: file, version name or 'current' (default: the run's)")
    p.add_argument("--round", type=int, nargs="*", default=[],
                   help="only these queue rounds, to share a queue between reviewers")
    p.add_argument("--device", default=None)
    args = p.parse_args(argv)
    rdir = rv.review_dir(args.run)
    if not (rdir / "queue.csv").exists():
        sys.exit(f"No review queue in {rdir}. Make one first: python scripts/review.py queue <run>")
    args.on_open = None
    if args.repeat_check:
        todo = rv.cells_to_repeat(rdir, args.reviewer)
        for code, spots in todo.items():
            if area_check(rdir, code, spots, args, round_=2) != "next":
                return
        print("No cells left to repeat." if todo else
              "Nothing to repeat: no cells checked yet, or you have repeated them all.")
        return
    if args.checkpoint is None and args.model is None:
        args.checkpoint = _run_checkpoint(rdir)
    args.segment = None if args.no_sam else ClickSegmenter(args.model or _run_model(rdir), args.checkpoint, args.device)
    codes = [q["code"] for q in rv.read_queue(rdir)
             if not args.round or rv.tiling._as_int(q.get("round")) in args.round]
    if args.round and not codes:
        print(f"No tiles in round(s) {args.round}.")
    if args.code:
        codes = [args.code]
    print(f"Reviewing run {rdir.resolve().parent}")
    small = {q["code"] for q in rv.read_queue(rdir) if q.get("pick") == "field"}
    skipped = rv.read_skips(rdir)
    if args.code in skipped:
        print(f"{args.code} is skipped ({skipped[args.code].get('why') or 'no reason given'}); opening it anyway. "
              f"Put it back with: python scripts/review.py skip {args.run} {args.code} --undo")
    elif not args.code and skipped:
        print(f"{sum(c in skipped for c in codes)} skipped tiles left out (review/skip.csv)")
    for code in codes:
        if code in skipped and not args.code:
            continue
        n_check = args.check if args.check is not None else 4 if code in small else 15
        done = rv.reviewed_codes(rdir)
        if code not in done or args.code:
            if review_tile(rdir, code, args, f"{len(done)} of {len(rv.read_queue(rdir))} reviewed") != "next":
                return
        spots = rv.cells_to_trace(rdir, code, n_check) if n_check > 0 else []
        if spots and area_check(rdir, code, spots, args) != "next":
            return
    print(f"Done. Counts and areas: python scripts/review.py count {args.run}")


if __name__ == "__main__":
    main()
