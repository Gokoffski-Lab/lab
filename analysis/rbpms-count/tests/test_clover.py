"""Clover layout, sampling fields, and the batch + review in fields mode (stand-in segmenter)."""
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

try:
    import tifffile
except ImportError:                                   # pragma: no cover
    tifffile = None
try:
    import scipy  # noqa: F401
except ImportError:                                   # pragma: no cover
    scipy = None

HERE = Path(__file__).resolve().parent
for p in (HERE.parent / "scripts", HERE):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import clover  # noqa: E402
import mark_clover as mk  # noqa: E402
import microsam_batch as mb  # noqa: E402
import review as rv  # noqa: E402
from test_microsam_batch import disc, fake_segment  # noqa: E402

UM_PER_PX = 4.0          # a 382 um field is 96 px; the test clover is 2.8 mm across


def clover_image(w=1600, h=1500, cx=790, cy=760, r=700, cuts=(30, 120, 210, 300), tear=None,
                 cell_step=None):
    """A disc of tissue with 4 radial cuts that widen towards the edge (a flat-mount clover).
    `tear` = (x, y, radius) punches a hole. `cell_step` puts r=5 cells on a grid in the tissue."""
    yy, xx = np.mgrid[0:h, 0:w]
    rr = np.hypot(xx - cx, yy - cy)
    ang = np.degrees(np.arctan2(xx - cx, -(yy - cy))) % 360
    m = rr < r
    for c in cuts:
        d = np.abs((ang - c + 180) % 360 - 180)
        half = np.degrees(np.arctan2(0.35 * np.clip(rr - 0.2 * r, 0, None), rr + 1e-6))
        m &= ~((d < half) & (rr > 0.2 * r))
    if tear:
        m &= np.hypot(xx - tear[0], yy - tear[1]) > tear[2]
    img = np.zeros((h, w), np.uint16)
    img[m] = 200 + np.random.default_rng(0).integers(0, 20, int(m.sum()))
    cells = []
    if cell_step:
        for y in range(10, h - 10, cell_step):
            for x in range(10, w - 10, cell_step):
                if m[y - 6:y + 7, x - 6:x + 7].all():
                    disc(img, x, y, 5)
                    cells.append((x, y))
    return img, m, cells


@unittest.skipIf(scipy is None, "scipy is not installed")
class TestLayout(unittest.TestCase):
    def plan(self, img, **kw):
        return clover.plan_fields(img, UM_PER_PX, "S", "I", **kw)

    def test_cuts_petals_and_fields(self):
        img, m, _ = clover_image()
        lay, fields, _ = self.plan(img)
        self.assertEqual(lay["method"], "auto")
        cuts = sorted(float(a) for a in lay["cut_angles"].split(";"))
        for got, want in zip(cuts, (30, 120, 210, 300)):
            self.assertLess(clover._circ_dist(got, want), 6)
        self.assertAlmostEqual(float(lay["centre_x"]), 790, delta=25)
        self.assertAlmostEqual(float(lay["centre_y"]), 760, delta=25)
        # a = the petal nearest 12 o'clock (axis at 345 deg), then clockwise
        angles = [float(a) for a in lay["petal_angles"].split(";")]
        self.assertLess(clover._circ_dist(angles[0], 345), 6)
        self.assertEqual([f["field"] for f in fields],
                         [f"{p}{k}" for p in "abcd" for k in (1, 2, 3)])
        side = round(clover.FIELD_UM / UM_PER_PX)
        boxes = []
        for f in fields:
            self.assertEqual((f["x1"] - f["x0"], f["y1"] - f["y0"]), (side, side))
            self.assertGreaterEqual(f["tissue_fraction"], 0.9)
            self.assertTrue(m[int(f["centre_y"]), int(f["centre_x"])])
            boxes.append((f["x0"], f["y0"], f["x1"], f["y1"]))
        for i, a in enumerate(boxes):                      # no two fields overlap
            for b in boxes[i + 1:]:
                self.assertFalse(a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3])
        for p in "abcd":                                   # central < mid < peripheral, in thirds
            d = [f["distance_um"] for f in fields if f["petal"] == p]
            reach = fields[0]["petal_radius_um"]
            self.assertEqual(d, sorted(d))
            self.assertLess(d[-1], reach)
            self.assertGreater(d[-1], 2 * reach / 3)

    def test_rotated_clover(self):
        img, _, _ = clover_image(cuts=(0, 90, 180, 270))
        lay, fields, _ = self.plan(img)
        angles = [float(a) for a in lay["petal_angles"].split(";")]
        self.assertLess(clover._circ_dist(angles[0], 45), 6)   # nearest 12 o'clock, clockwise
        self.assertEqual(len(fields), 12)

    def test_no_cuts_falls_back_to_sectors(self):
        img, _, _ = clover_image(cuts=())
        lay, fields, _ = self.plan(img)
        self.assertEqual(lay["method"], "sectors")
        self.assertEqual(len(fields), 12)

    def test_hand_placed_layout(self):
        img, _, _ = clover_image()
        lay, fields, _ = self.plan(img, override=dict(centre_x="800", centre_y="750",
                                                      petal_angles="75;165;255;345"))
        self.assertEqual(lay["method"], "manual")
        self.assertAlmostEqual(float(lay["centre_x"]), 800, delta=3)
        self.assertEqual(lay["petal_angles"], "345.0;75.0;165.0;255.0")
        self.assertTrue(all(f["method"] == "manual" for f in fields))

    def test_tissue_from_all_channels(self):
        img, m, _ = clover_image()
        rbpms = img.copy()
        rbpms[1000:][m[1000:]] = 3                  # the lower part has almost no RBPMS signal
        both, _, _ = self.plan(rbpms, shrunk=clover.combine_channels([rbpms, img]))
        self.assertEqual(both["method"], "auto")
        self.assertAlmostEqual(float(both["centre_y"]), 760, delta=25)

    def test_dim_tissue_counts_in_a_stitched_scan(self):
        img, m, _ = clover_image()
        rng = np.random.default_rng(2)
        scan = np.zeros(m.shape, bool)               # the scanned area: a staircase of tiles
        for y in range(0, 1500, 250):
            for x in range(0, 1600, 250):
                if m[y:y + 250, x:x + 250].any():
                    scan[y:y + 250, x:x + 250] = True
        img[scan & ~m] = 4 + rng.integers(0, 3, int((scan & ~m).sum()))       # slide
        low = np.zeros(m.shape, bool); low[1000:] = True
        img[low & m] = 25 + rng.integers(0, 8, int((low & m).sum()))         # dim lower part
        lay, fields, pic = self.plan(img)
        self.assertEqual(lay["method"], "auto")
        self.assertAlmostEqual(float(lay["centre_y"]), 760, delta=25)
        self.assertAlmostEqual(float(lay["centre_x"]), 790, delta=25)
        # the tissue, not the scan: few slide pixels count as tissue, the dim part does
        f = pic["f"]
        small_m = clover.shrink(m.astype(np.float32), f) > 0.5
        small_scan = clover.shrink((scan & ~m).astype(np.float32), f) > 0.5
        self.assertLess(pic["mask"][small_scan].mean(), 0.2)   # closing bridges the narrow cut ends
        self.assertGreater(pic["mask"][small_m & (clover.shrink(low.astype(np.float32), f) > 0.5)].mean(), 0.9)

    def test_tissue_without_padding_uses_a_threshold(self):
        img, m, _ = clover_image()
        img[~m] = 20 + np.random.default_rng(1).integers(0, 10, int((~m).sum()))   # slide, no padding
        lay, fields, _ = self.plan(img)
        self.assertEqual(lay["method"], "auto")
        self.assertAlmostEqual(float(lay["centre_x"]), 790, delta=25)

    def test_hand_placed_petal_tips(self):
        img, _, _ = clover_image()
        tips = "1300,300;1350,1200;300,1300;250,250"
        lay, fields, _ = self.plan(img, override=dict(centre_x="790", centre_y="760", petal_tips=tips))
        self.assertEqual(lay["method"], "manual")
        self.assertEqual(lay["petal_tips"], tips)
        # a = the tip nearest 12 o'clock (upper left here, 313 deg), then clockwise (upper right)
        ang = [float(a) for a in lay["petal_angles"].split(";")]
        self.assertLess(clover._circ_dist(ang[0], clover._compass(-540, -510)), 1)
        self.assertLess(clover._circ_dist(ang[1], clover._compass(510, -460)), 1)
        reach = math.hypot(540, 510) * UM_PER_PX
        a3 = next(f for f in fields if f["field"] == "a3")
        self.assertAlmostEqual(a3["petal_radius_um"], reach, delta=5)
        self.assertTrue(2 * reach / 3 < a3["distance_um"] < reach)

    def test_field_slides_off_a_tear(self):
        img, _, _ = clover_image()
        _, before, _ = self.plan(img)
        a2 = next(f for f in before if f["field"] == "a2")
        torn, _, _ = clover_image(tear=(a2["centre_x"], a2["centre_y"], 35))
        _, after, _ = self.plan(torn)
        b = next(f for f in after if f["field"] == "a2")
        self.assertNotEqual(b["moved_um"], 0)
        self.assertGreaterEqual(b["tissue_fraction"], 0.9)
        reach = b["petal_radius_um"]
        self.assertTrue(reach / 3 < b["distance_um"] < 2 * reach / 3)   # still in the mid third


@unittest.skipIf(tifffile is None or scipy is None, "tifffile / scipy not installed")
class TestFieldsRun(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.data, self.out = root / "data", root / "run"
        (self.data / "9001L").mkdir(parents=True)
        self.img, self.mask, self.cells = clover_image(cell_step=24)
        tifffile.imwrite(self.data / "9001L" / "9001L_clover.tif", self.img, imagej=True,
                         resolution=(1 / UM_PER_PX, 1 / UM_PER_PX), metadata={"unit": "micron"})
        self.s = mb.Settings(sampling="fields", max_diameter_um=60.0)
        (self.row,) = mb.run(self.data, self.out, self.s, segment=fake_segment, progress=False)

    def tearDown(self):
        self.tmp.cleanup()

    def truth(self):
        out = {}
        for f in clover_fields(self.out):
            out[f["tile"]] = sum(int(f["x0"]) <= x < int(f["x1"]) and int(f["y0"]) <= y < int(f["y1"])
                                 for x, y in self.cells)
        return out

    def test_counts_only_the_fields(self):
        self.assertEqual(self.row["tiles"], 12)
        self.assertEqual(self.row["tiles_done"], 12)
        rows = mb.fold_fields(self.out)
        self.assertEqual(len(rows), 12)
        truth = self.truth()
        for r in rows:
            self.assertEqual(r["cells"], truth[r["tile"]], r["tile"])
        self.assertEqual(self.row["cells"], sum(truth.values()))
        side_mm = round(clover.FIELD_UM / UM_PER_PX) * UM_PER_PX / 1000
        self.assertAlmostEqual(self.row["area_mm2"], 12 * side_mm ** 2, places=4)
        self.assertTrue((self.out / "fields" / "9001L" / "9001L_clover.jpg").exists())
        self.assertTrue((self.out / "counts" / "field_counts.csv").exists())

    def test_resume_does_not_recount(self):
        calls = []
        mb.run(self.data, self.out, self.s, segment=lambda w: calls.append(1) or fake_segment(w),
               progress=False)
        self.assertEqual(calls, [])

    def test_hand_layout_replaces_the_fields(self):
        layout = self.out / "my_layout.csv"
        layout.write_text("sample,image,centre_x,centre_y,petal_angles\n"
                          "9001L,9001L_clover,800,750,75;165;255;345\n", encoding="utf-8")
        calls = []
        s = mb.Settings(sampling="fields", max_diameter_um=60.0, layout=str(layout))
        mb.run(self.data, self.out, s, segment=lambda w: calls.append(1) or fake_segment(w),
               progress=False)
        self.assertEqual(len(calls), 12)
        self.assertTrue(all(f["method"] == "manual" for f in clover_fields(self.out)))
        calls.clear()                                         # same layout again: nothing to do
        mb.run(self.data, self.out, s, segment=lambda w: calls.append(1) or fake_segment(w),
               progress=False)
        self.assertEqual(calls, [])

    def test_marks_next_to_the_images_are_used(self):
        ov = mk.override_from_marks(790, 760, 50, [(200, 1050), (1000, 1250), (1150, 400), (350, 250)], UM_PER_PX)
        mk.write_mark(self.data / "clover_marks.csv", dict(sample="9001L", image="9001L_clover", **ov))
        mb.run(self.data, self.out, self.s, segment=fake_segment, progress=False)
        (lay,) = mb.tiling.read_csv_rows(self.out / "counts" / "clover_layout.csv")
        self.assertEqual(lay["method"], "manual")
        self.assertEqual(float(lay["onh_radius_um"]), 200)

    def test_review_takes_whole_retinas(self):
        new = rv.build_queue(self.out, n_tiles=50, progress=False)
        self.assertEqual(len(new), 12)
        self.assertEqual({q["pick"] for q in new}, {"field"})
        self.assertEqual(rv.build_queue(self.out, n_tiles=50, progress=False), [])
        # review one field: delete one cell
        code = new[0]["code"]
        t = rv.load_tile(self.out / "review", code)
        final = t["counted"].copy()
        ids = rv.owned(final, t["tile"])
        if len(ids):
            rv.delete_object(final, int(ids[0]))
        rv.save_review(self.out / "review", code, final, "WL", rv._now())
        (img,) = rv.fold_reviewed(self.out)
        self.assertEqual(img["tiles_reviewed"], 1)
        self.assertEqual(img["cells"], self.row["cells"] - (1 if len(ids) else 0))
        self.assertTrue(img["cells_per_mm2"])
        fields = {r["tile"]: r for r in clover_counts(self.out) if r["reviewed_cells"] != ""}
        self.assertEqual(list(fields), [new[0]["tile"]])


    def test_queue_knows_the_clover_centre(self):
        new = rv.build_queue(self.out, n_tiles=50, progress=False)
        lay = mb.tiling.read_csv_rows(self.out / "counts" / "clover_layout.csv")[0]
        for q in new:
            self.assertEqual((q["onh_x"], q["onh_y"]), (lay["centre_x"], lay["centre_y"]))
            m = rv.centre_marker(q)
            self.assertTrue(m["label"].startswith("ONH "))
            self.assertAlmostEqual(m["distance_um"], float(q["distance_um"]), delta=0.2 * float(q["distance_um"]))
            # the arrow starts in the middle of the field and points at the centre
            (sy, sx), (ey, ex), (oy, ox) = m["start"], m["end"], m["onh"]
            v1, v2 = (ey - sy, ex - sx), (oy - sy, ox - sx)
            cos = (v1[0] * v2[0] + v1[1] * v2[1]) / (math.hypot(*v1) * math.hypot(*v2))
            self.assertGreater(cos, 0.999)
            t = rv.tile_from_row(q)
            self.assertTrue(t.core_x0 - t.x0 - 1 <= ex <= t.core_x1 - t.x0 + 1)
            self.assertTrue(t.core_y0 - t.y0 - 1 <= ey <= t.core_y1 - t.y0 + 1)

    def test_points_review_from_fiji(self):
        new = rv.build_queue(self.out, n_tiles=50, progress=False)
        rdir = self.out / "review"
        q = next(q for q in new if int(q["auto_cells"]) >= 2)
        auto = [c for c in mb.tiling.read_csv_rows(rdir / "auto" / f"{q['code']}.csv")
                if c["status"] == "counted" and c["in_core"] == "True"]
        # Fiji: one automatic point removed, two added (one inside the field, one outside it)
        pts = [(c["x_px"], c["y_px"], "auto") for c in auto[1:]]
        pts += [(int(q["core_x0"]) + 5, int(q["core_y0"]) + 5, "added"),
                (int(q["core_x0"]) - 5, int(q["core_y0"]) - 5, "added")]
        (rdir / "points").mkdir()
        (rdir / "points" / f"{q['code']}.csv").write_text(
            "x_px,y_px,origin\n" + "".join(f"{x},{y},{o}\n" for x, y, o in pts), encoding="utf-8")
        (rdir / "fiji_log.csv").write_text(
            "code,sample,image,tile,reviewer,saved_at,seconds,auto_cells,removed,added,final_cells,note\n"
            f"{q['code']},{q['sample']},{q['image']},{q['tile']},WL,2026-12-07 12:00:00,30,"
            f"{len(auto)},1,1,{len(auto)},\n", encoding="utf-8")
        self.assertIn(q["code"], rv.reviewed_codes(rdir))
        (row,) = rv.count_reviewed(self.out)
        self.assertEqual(row["tool"], "fiji")
        self.assertEqual((row["auto_cells"], row["reviewed_cells"]), (len(auto), len(auto)))
        self.assertEqual((row["removed"], row["added"]), (1, 1))
        (img,) = rv.fold_reviewed(self.out)
        self.assertEqual(img["cells"], self.row["cells"])
        f = next(r for r in clover_counts(self.out) if r["tile"] == q["tile"])
        self.assertEqual(int(f["reviewed_cells"]), len(auto))


@unittest.skipIf(tifffile is None or scipy is None, "tifffile / scipy not installed")
class TestTwoChannelRun(unittest.TestCase):
    def test_batch_finds_the_tissue_on_every_channel(self):
        img, m, _ = clover_image(cell_step=40)
        rbpms = img.copy()
        rbpms[1000:][m[1000:]] = 3
        with tempfile.TemporaryDirectory() as d:
            data, out = Path(d) / "data", Path(d) / "run"
            (data / "9002L").mkdir(parents=True)
            tifffile.imwrite(data / "9002L" / "two.tif", np.stack([rbpms, img]), imagej=True,
                             resolution=(1 / UM_PER_PX, 1 / UM_PER_PX),
                             metadata={"unit": "micron", "axes": "CYX"})
            mb.run(data, out, mb.Settings(sampling="fields", max_diameter_um=60.0),
                   segment=fake_segment, progress=False)
            (lay,) = mb.tiling.read_csv_rows(out / "counts" / "clover_layout.csv")
            self.assertEqual(lay["method"], "auto")
            self.assertAlmostEqual(float(lay["centre_y"]), 760, delta=25)


@unittest.skipIf(scipy is None, "scipy is not installed")
class TestOnhAndMarks(unittest.TestCase):
    def test_fields_stay_outside_the_onh_disc(self):
        img, _, _ = clover_image()
        r_um = 300.0
        lay, fields, pic = clover.plan_fields(img, UM_PER_PX, "S", "I", override=dict(
            centre_x="790", centre_y="760", onh_radius_um=str(r_um)))
        self.assertEqual(float(lay["onh_radius_um"]), r_um)
        r = r_um / UM_PER_PX
        for f in fields:                          # no corner of a field inside the disc
            nx = min(max(790, f["x0"]), f["x1"])
            ny = min(max(760, f["y0"]), f["y1"])
            self.assertGreater(math.hypot(nx - 790, ny - 760), r - 1, f["field"])
        # the petal runs from the rim: field 1 sits further out than without a disc
        _, plain, _ = clover.plan_fields(img, UM_PER_PX, "S", "I", override=dict(centre_x="790", centre_y="760"))
        d = {f["field"]: f["distance_um"] for f in plain}
        self.assertGreater(next(f for f in fields if f["field"] == "a1")["distance_um"], d["a1"])
        with tempfile.TemporaryDirectory() as t:
            self.assertTrue(clover.save_overview(Path(t) / "o.jpg", pic, fields).exists())

    def test_marks_round_trip(self):
        x, y, r = mk.onh_from_ellipse(mk.ellipse_from_onh(800.0, 750.0, 40.0))
        self.assertEqual((x, y, r), (800.0, 750.0, 40.0))
        ov = mk.override_from_marks(x, y, r, [(300, 1300), (1200, 1350)], UM_PER_PX)
        self.assertEqual(ov["petal_tips"], "1300,300;1350,1200")
        self.assertEqual(ov["onh_radius_um"], "160")
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "clover_marks.csv"
            mk.write_mark(p, dict(sample="S", image="I", **ov, marked_by="WL"))
            mk.write_mark(p, dict(sample="S", image="I", **ov, marked_by="AB"))     # replaces
            marks = mk.read_marks(p)
            self.assertEqual(list(marks), [("S", "I")])
            self.assertEqual(marks[("S", "I")]["marked_by"], "AB")
            x2, y2, r2, tips = mk.starting_marks(marks[("S", "I")], {}, UM_PER_PX)
            self.assertEqual((x2, y2, round(r2), tips), (800.0, 750.0, 40, [(300.0, 1300.0), (1200.0, 1350.0)]))

    def test_preview_matches_the_batch_layout(self):
        img, _, _ = clover_image()
        shrunk = clover.combine_channels([img], max_px=1024)
        auto, fields, _ = mk.preview(img.shape, UM_PER_PX, shrunk, None, clover.FIELD_UM)
        self.assertEqual(auto["method"], "auto")
        self.assertEqual(len(fields), 12)
        x, y, r, tips = mk.starting_marks(None, auto, UM_PER_PX)
        self.assertEqual(len(tips), 4)
        ov = mk.override_from_marks(x, y, r, tips, UM_PER_PX)
        lay, fields2, _ = mk.preview(img.shape, UM_PER_PX, shrunk, ov, clover.FIELD_UM)
        self.assertEqual(lay["method"], "manual")
        self.assertEqual(len(fields2), 12)


class TestSettings(unittest.TestCase):
    def test_older_run_folder_without_sampling_keys_still_resumes(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            key = mb.Settings().result_key()
            for k in ("sampling", "field_um", "fields_per_petal", "field_min_tissue"):
                key.pop(k)
            (out / "counts").mkdir()
            (out / "counts" / "run.json").write_text(json.dumps({"settings": key}), encoding="utf-8")
            (out / "counts" / "tiles.csv").write_text("sample,tile\nS,T\n", encoding="utf-8")
            mb.check_settings(out, mb.Settings())                      # no error
            with self.assertRaises(ValueError):
                mb.check_settings(out, mb.Settings(sampling="fields"))

    def test_field_is_one_20x_field(self):
        self.assertAlmostEqual((clover.FIELD_UM / 1000) ** 2, clover.FIELD_AREA_MM2, places=3)
        self.assertEqual(math.floor(clover.FIELD_UM), 382)


def clover_counts(out):
    return mb.tiling.read_csv_rows(Path(out) / "counts" / "field_counts.csv")


def clover_fields(out):
    return mb.tiling.read_csv_rows(Path(out) / "counts" / "fields.csv")


if __name__ == "__main__":
    unittest.main()
