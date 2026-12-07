"""Review micro-SAM tiles in napari, one tile at a time. See `review.py` for the workflow.

    conda activate rbpms-microsam
    python scripts/review_napari.py output-microsam/<run> --reviewer WL

What the window shows (one 2048 px tile plus its margin):
- **image**: the RBPMS channel, contrast-stretched as in the batch run.
- **cells** (magenta; micro-SAM's `committed_objects` layer when the micro-SAM tools are on): the
  cells that will be counted. Starts as micro-SAM's automatic cells. This is what gets saved.
- **review: clusters** (cyan): objects too large to be one cell, usually touching cells.
- **review: dim** (yellow): objects fainter than the contrast rule. Real cells or background.
- **set aside: background** (orange, hidden): objects both too large and too dim, usually
  background polygons. Not reviewed; tick its eye to see them and Shift-A one back as a cell.
- **neighbours** (grey, not editable): cells that belong to the next tile, for context.
- **counting area** (white box): only cells whose centre lies inside it are counted for this
  tile; the next tile counts the rest. In a fields run this is the sampling field.
- **towards centre (ONH)** (yellow line, fields runs only): points from the middle of the field
  towards the clover centre, labelled with the distance.

Keys (also buttons in the panel on the right); the mouse pointer picks the object:
- Shift-A  accept the cyan/yellow object as one cell
- Shift-W  split the cyan/yellow object into cells automatically (check the result!)
- Shift-X  delete the object (a review object, or else a cell)
- Shift-N  save this tile and open the next one

To split a cluster by hand with micro-SAM: click once on each cell with the point tool, tick
"batched" (one object per point) if offered, press S to segment and C to commit, then Shift-X on
the cyan object. Or paint and erase in the cells layer with napari's own tools. Every tile must be
saved with Shift-N (or Save); objects left in the review layers are saved as not counted.
"""
from __future__ import annotations

import argparse
import inspect
import json
import sys
from pathlib import Path

import numpy as np

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import review as rv  # noqa: E402

COLOURS = {"review: clusters": "cyan", "review: dim": "yellow", "neighbours": "gray",
           "set aside: background": "orange"}


def _one_colour(layer, colour: str, contour: int = 2):
    """Draw every object of a labels layer in one colour, as outlines."""
    try:
        from napari.utils.colormaps import DirectLabelColormap
        layer.colormap = DirectLabelColormap(color_dict={None: colour, 0: "transparent"})
    except Exception:                                    # older napari: keep its random colours
        pass
    try:
        layer.contour = contour
    except Exception:
        pass


def _call(fn, **kw):
    """Call `fn` with the keyword arguments it accepts (micro-SAM's signatures change by version)."""
    params = inspect.signature(fn).parameters
    if any(p.kind == p.VAR_KEYWORD for p in params.values()):
        return fn(**kw)
    return fn(**{k: v for k, v in kw.items() if k in params})


def _run_model(rdir: Path) -> str:
    run_json = rdir.parent / "counts" / "run.json"
    try:
        return json.loads(run_json.read_text())["settings"]["model"]
    except Exception:
        return "hvit_b_cells"


def _annotator():
    """micro-SAM's 2D annotator: `annotator` in micro-SAM 2, `annotator_2d` in version 1."""
    import micro_sam.sam_annotator as sa
    fn = getattr(sa, "annotator", None) or getattr(sa, "annotator_2d", None)
    if fn is None:
        raise ImportError("micro_sam.sam_annotator has neither `annotator` nor `annotator_2d`")
    return fn


def open_viewer(t: dict, start: np.ndarray, args, embedding: Path):
    """A napari viewer with the image and the editable cells layer, using micro-SAM's annotator
    when possible. Returns (viewer, cells_layer, using_sam)."""
    import napari
    if not args.no_sam:
        try:
            embedding.parent.mkdir(parents=True, exist_ok=True)
            viewer = _call(_annotator(), image=t["image"], ndim=2, embedding_path=str(embedding),
                           segmentation_result=start.astype(np.uint32), model_type=args.model,
                           checkpoint_path=args.checkpoint, device=args.device,
                           tile_shape=(args.sam_tile, args.sam_tile) if args.sam_tile else None,
                           halo=(args.sam_halo, args.sam_halo) if args.sam_tile else None,
                           return_viewer=True)
            return viewer, viewer.layers["committed_objects"], True
        except Exception as e:                           # still useful without SAM: paint / erase
            bar = "!" * 78
            print(f"\n{bar}\n  micro-SAM tools could not start: {type(e).__name__}: {e}\n"
                  "  Opening napari WITHOUT them: split clusters with Shift-W or by painting.\n"
                  f"  (Start with --no-sam to skip this message.)\n{bar}\n", file=sys.stderr)
    viewer = napari.Viewer()
    viewer.add_image(t["image"], name="image")
    return viewer, viewer.add_labels(start.astype(np.uint32), name="cells"), False


def review_tile(rdir: Path, code: str, args, position: str) -> str:
    """Open one tile. Returns "next" (saved, go on), "quit" or "closed" (window closed)."""
    import napari
    from magicgui.widgets import Container, Label, PushButton

    t = rv.load_tile(rdir, code)
    opened = rv._now()
    again = t["corrected"] is not None
    start = t["corrected"] if again else t["counted"]
    viewer, cells, sam = open_viewer(t, start, args, rdir / "embeddings" / f"{code}.zarr")
    viewer.title = f"RGC review {code} ({position}){'  - reviewed before' if again else ''}"

    nb = viewer.add_labels(t["neighbours"], name="neighbours", opacity=0.5)
    _one_colour(nb, COLOURS["neighbours"])
    nb.editable = False
    review_layers = []
    for key, name in (("dim", "review: dim"), ("clusters", "review: clusters")):
        data = np.zeros_like(t[key]) if again else t[key].copy()
        layer = viewer.add_labels(data.astype(np.uint32), name=name)
        _one_colour(layer, COLOURS[name])
        review_layers.append(layer)
    bg = viewer.add_labels(np.zeros_like(t["background"]) if again else t["background"].copy(),
                           name="set aside: background", visible=False)
    _one_colour(bg, COLOURS["set aside: background"])
    y0, x0, y1, x1 = t["core"]
    viewer.add_shapes([np.array([[y0, x0], [y1, x1]])], shape_type="rectangle", name="counting area",
                      edge_color="white", face_color="transparent", edge_width=3, opacity=0.6)
    mark = rv.centre_marker(t["queue"])           # fields runs: which way is the clover centre
    if mark:
        viewer.add_shapes([np.array([mark["start"], mark["end"]])], shape_type="line",
                          name="towards centre (ONH)", edge_color="#ffd400", edge_width=4,
                          text={"string": [mark["label"]], "color": "#ffd400", "size": 14})
    _one_colour(cells, "magenta", contour=2)       # outlines keep touching cells apart
    viewer.layers.selection.active = cells
    diam = rv.cell_diameter_px(t["um_per_px"], cells=t["cells"])
    state = {"result": "closed"}
    status = Label(value="")

    def update_status(msg: str = ""):
        left = sum(len(np.unique(l.data[l.data > 0])) for l in review_layers)
        counted = len(rv.owned(np.asarray(cells.data), t["tile"]))
        status.value = f"{counted} cells counted, {left} objects to review" + (f"\n{msg}" if msg else "")

    def refresh(msg: str = ""):
        for layer in (cells, *review_layers, bg):
            layer.refresh()
        update_status(msg)

    # micro-SAM's commit and napari's brush change the cells layer without our buttons
    for ev in ("data", "paint", "set_data"):
        if hasattr(cells.events, ev):
            getattr(cells.events, ev).connect(lambda e: update_status())

    def under_cursor():
        pos = viewer.cursor.position
        y, x = pos[-2], pos[-1]
        for layer in reversed(review_layers):          # clusters first, then dim
            lid = rv.object_at(layer.data, y, x)
            if lid:
                return layer, lid
        if bg.visible:                                 # set-aside objects, only when shown
            lid = rv.object_at(bg.data, y, x)
            if lid:
                return bg, lid
        lid = rv.object_at(cells.data, y, x)
        return (cells, lid) if lid else (None, 0)

    def accept(*_):
        layer, lid = under_cursor()
        if layer is None or layer is cells:
            return refresh("Point at a cyan or yellow object to accept it.")
        rv.move_object(layer.data, cells.data, lid)
        refresh("Accepted as one cell.")

    def split(*_):
        layer, lid = under_cursor()
        if layer is None or layer is cells:
            return refresh("Point at a cyan or yellow object to split it.")
        pieces = rv.split_object(np.asarray(viewer.layers["image"].data), layer.data == lid, diam)
        new = rv.add_pieces(cells.data, pieces)
        rv.delete_object(layer.data, lid)
        refresh(f"Split into {len(new)} cells. Check them; Shift-X deletes a wrong one.")

    def delete(*_):
        layer, lid = under_cursor()
        if layer is None:
            return refresh("Nothing under the pointer.")
        rv.delete_object(layer.data, lid)
        refresh("Deleted.")

    def accept_rest(*_):
        for layer in review_layers:
            for lid in np.unique(layer.data[layer.data > 0]):
                rv.move_object(layer.data, cells.data, int(lid))
        refresh("Every remaining review object accepted as one cell.")

    def reject_rest(*_):
        for layer in review_layers:
            layer.data[:] = 0
        refresh("Every remaining review object rejected.")

    def save(*_):
        state["saved"] = True
        left = sum(len(np.unique(l.data[l.data > 0])) for l in review_layers)
        row = rv.save_review(rdir, code, np.asarray(cells.data), args.reviewer, opened, undecided=left)
        refresh(f"Saved: {row['final_cells']} cells ({row['added']} added, {row['removed']} removed).")
        return row

    def save_next(*_):
        save()
        state["result"] = "next"
        viewer.close()

    def save_quit(*_):
        save()
        state["result"] = "quit"
        viewer.close()

    buttons = [("Accept as one cell  [Shift-A]", accept), ("Split automatically  [Shift-W]", split),
               ("Delete  [Shift-X]", delete), ("Accept all remaining", accept_rest),
               ("Reject all remaining", reject_rest), ("Save", save),
               ("Save and next tile  [Shift-N]", save_next), ("Save and quit", save_quit)]
    widgets = []
    for text, fn in buttons:
        b = PushButton(text=text)
        b.changed.connect(fn)
        widgets.append(b)
    panel = Container(widgets=[status, *widgets])
    try:                    # a tab beside micro-SAM's panel, so the image keeps room on a laptop screen
        viewer.window.add_dock_widget(panel, name="RGC review", area="right", tabify=True)
    except TypeError:
        viewer.window.add_dock_widget(panel, name="RGC review", area="right")
    for key, fn in (("Shift-A", accept), ("Shift-W", split), ("Shift-X", delete), ("Shift-N", save_next)):
        viewer.bind_key(key, lambda v, fn=fn: fn(), overwrite=True)
    refresh("micro-SAM tools on the left." if sam else "")
    napari.run()
    emb = rdir / "embeddings" / f"{code}.zarr"
    if state.get("saved") and not args.keep_embeddings and emb.exists():
        import shutil                                   # about 250 MB per tile
        shutil.rmtree(emb, ignore_errors=True)
    return state["result"]


def main(argv=None):
    p = argparse.ArgumentParser(description="Review micro-SAM tiles in napari.")
    p.add_argument("run", help="the run folder (or its review/ folder)")
    p.add_argument("--reviewer", required=True, help="your initials, written in the review log")
    p.add_argument("--code", help="open this tile (e.g. T0007) instead of the next unreviewed one")
    p.add_argument("--no-sam", action="store_true", help="plain napari, without the micro-SAM tools")
    p.add_argument("--model", default=None, help="micro-SAM model (default: the batch run's)")
    p.add_argument("--checkpoint", default=None, help="a fine-tuned model file")
    p.add_argument("--device", default=None)
    p.add_argument("--sam-tile", type=int, default=1024,
                   help="micro-SAM works on pieces of this size, so small cells keep full resolution")
    p.add_argument("--sam-halo", type=int, default=64)
    p.add_argument("--keep-embeddings", action="store_true",
                   help="keep micro-SAM's data for saved tiles (about 250 MB each; reopening is then faster)")
    args = p.parse_args(argv)
    rdir = rv.review_dir(args.run)
    if not (rdir / "queue.csv").exists():
        sys.exit(f"No review queue in {rdir}. Make one first: python scripts/review.py queue <run>")
    args.model = args.model or _run_model(rdir)
    queue = [q["code"] for q in rv.read_queue(rdir)]
    code = args.code or rv.next_code(rdir)
    while code:
        done = len(rv.reviewed_codes(rdir))
        result = review_tile(rdir, code, args, f"{done} of {len(queue)} reviewed")
        if result != "next" or args.code:
            break
        code = rv.next_code(rdir, after=code)
    else:
        print("Every queued tile is reviewed. Count them with: python scripts/review.py count <run>")


if __name__ == "__main__":
    main()
