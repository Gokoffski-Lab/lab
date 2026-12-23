"""Review queue, edits and counts from corrected tiles, with the stand-in segmenter of
test_microsam_batch (no napari, no PyTorch, no real images)."""
import csv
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
    import skimage  # noqa: F401
except ImportError:                                   # pragma: no cover
    skimage = None

HERE = Path(__file__).resolve().parent
for p in (HERE.parent / "scripts", HERE):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import microsam_batch as mb  # noqa: E402
import review as rv  # noqa: E402
from test_microsam_batch import disc, fake_segment  # noqa: E402

UM_PER_PX = 0.5          # cells r=12 px = 12 um across; clusters of three are > 16 um
MAX_UM = 16.0


def retina(w=700, h=520):
    """A grid of single cells, plus two clusters of three touching cells (too large to count)."""
    img = (200 + np.random.default_rng(0).integers(1, 20, (h, w))).astype(np.uint16)   # tissue
    singles = [(x, y) for y in range(40, h - 30, 70) for x in range(40, w - 30, 70)
               if not (150 < x < 330 and 150 < y < 330) and not (430 < x < 620 and 300 < y < 480)]
    for x, y in singles:
        disc(img, x, y, 12)
    clusters = [[(190, 190), (212, 190), (201, 209)], [(460, 380), (482, 380), (471, 399)]]   # off tile borders
    for cl in clusters:
        for x, y in cl:
            disc(img, x, y, 12, value=2400)
            disc(img, x, y, 5, value=3000)           # brighter centre, as a soma in RBPMS
    return img, singles, clusters


@unittest.skipIf(tifffile is None, "tifffile is not installed")
class TestReview(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.data, self.out = root / "data", root / "run"
        (self.data / "9001L").mkdir(parents=True)
        self.img, self.singles, self.clusters = retina()
        tifffile.imwrite(self.data / "9001L" / "9001L_a1.tif", self.img, imagej=True,
                         resolution=(1 / UM_PER_PX, 1 / UM_PER_PX), metadata={"unit": "micron"})
        self.s = mb.Settings(tile_px=256, max_diameter_um=MAX_UM)
        (self.row,) = mb.run(self.data, self.out, self.s, segment=fake_segment, progress=False)
        self.rdir = self.out / "review"

    def tearDown(self):
        self.tmp.cleanup()

    def test_batch_sends_clusters_to_review(self):
        self.assertEqual(self.row["cells"], len(self.singles))
        self.assertEqual(self.row["to_review"], 2)

    def test_queue_copies_what_a_reviewer_needs(self):
        new = rv.build_queue(self.out, n_tiles=4, audit_fraction=0.25, seed=1, progress=False)
        self.assertEqual(len(new), 3)                     # only 2 tiles have anything to review
        self.assertEqual(sum(q["pick"] == "audit" for q in new), 1)
        # both tiles holding a cluster are in the review picks
        self.assertEqual(sum(tiling_int(q["to_review"]) for q in new), 2)
        for q in new:
            for f in ("images/{}.tif", "auto/{}.tif", "auto/{}.csv"):
                self.assertTrue((self.rdir / f.format(q["code"])).exists())
            img = tifffile.imread(self.rdir / "images" / f"{q['code']}.tif")
            self.assertEqual(img.dtype, np.uint8)
            self.assertEqual(img.shape, (int(q["h"]), int(q["w"])))
        again = rv.build_queue(self.out, n_tiles=4, progress=False)
        self.assertFalse({(q["sample"], q["tile"]) for q in new} & {(q["sample"], q["tile"]) for q in again})
        self.assertEqual({q["round"] for q in rv.read_queue(self.rdir)}, {"1", "2"})
        self.assertEqual(len({q["code"] for q in rv.read_queue(self.rdir)}), 3 + len(again))

    def test_queue_finds_moved_images(self):
        moved = Path(self.tmp.name) / "elsewhere"
        self.data.rename(moved)                          # as if the batch ran on HPC3
        with self.assertRaises(FileNotFoundError):
            rv.build_queue(self.out, n_tiles=2, progress=False)
        new = rv.build_queue(self.out, n_tiles=2, progress=False, data=moved)
        self.assertEqual(len(new), 2)

    def test_old_label_format_is_refused(self):
        lab = next((self.out / "labels" / "9001L").glob("*.tif"))
        for f in (self.out / "labels" / "9001L").glob("*.tif"):
            tifffile.imwrite(f, np.zeros((5, 5), np.uint16))
        self.assertTrue(lab.exists())
        with self.assertRaises(ValueError):
            rv.build_queue(self.out, n_tiles=3, progress=False)

    @unittest.skipIf(skimage is None, "scikit-image is not installed")
    def test_review_round_trip(self):
        rv.build_queue(self.out, n_tiles=6, audit_fraction=0, seed=0, progress=False)
        codes = [q["code"] for q in rv.read_queue(self.rdir) if tiling_int(q["to_review"])]
        self.assertEqual(len(codes), 2)
        removed_total = added_total = 0
        for code in codes:
            t = rv.load_tile(self.rdir, code)
            self.assertEqual(len(np.unique(t["clusters"][t["clusters"] > 0])), 1)
            self.assertIsNone(t["corrected"])
            final = t["counted"].copy()
            clusters = t["clusters"].copy()
            # split the cluster (the reviewer clicks it), then delete one automatic cell
            cid = int(clusters.max())
            pieces = rv.split_object(t["image"], clusters == cid, rv.cell_diameter_px(UM_PER_PX, self.s))
            self.assertEqual(len(np.unique(pieces[pieces > 0])), 3)
            rv.add_pieces(final, pieces)
            rv.delete_object(clusters, cid)
            ids = rv.owned(final, t["tile"])
            victim = next(i for i in ids if (t["counted"] == i).any())
            self.assertTrue(rv.delete_object(final, int(victim)))
            row = rv.save_review(self.rdir, code, final, "WL", rv._now())
            self.assertEqual((row["removed"], row["added"], row["clusters_split"]), (1, 3, 1))
            self.assertEqual(row["kept"], row["auto_cells"] - 1)
            removed_total += row["removed"]
            added_total += row["added"]
            self.assertIsNotNone(rv.load_tile(self.rdir, code)["corrected"])
        self.assertIsNone(rv.next_code(self.rdir) in codes or None)
        agree = rv.count_reviewed(self.out)
        self.assertEqual(len(agree), 2)
        (img,) = rv.fold_reviewed(self.out)
        self.assertEqual(img["tiles_reviewed"], 2)
        self.assertEqual(img["auto_cells"], len(self.singles))
        self.assertEqual(img["cells"], len(self.singles) - removed_total + added_total)
        self.assertEqual(img["cells"], len(self.singles) - 2 + 6)
        # the whole-retina label image holds exactly the counted cells
        path = rv.stitch_retina(self.out, "9001L", "9001L_a1")
        whole = tifffile.imread(path)
        self.assertEqual(whole.shape, self.img.shape)
        self.assertEqual(len(np.unique(whole[whole > 0])), img["cells"])

    @unittest.skipIf(skimage is None, "scikit-image is not installed")
    def test_areas_and_hand_traces(self):
        rv.build_queue(self.out, n_tiles=2, audit_fraction=0, seed=1, progress=False)
        code = rv.read_queue(self.rdir)[0]["code"]
        t = rv.load_tile(self.rdir, code)
        start = rv.start_labels(t)
        self.assertEqual(len(np.unique(start)), len(np.unique(t["counted"])) + 1)      # plus the cluster
        big = int(t["clusters"].max())
        ys, xs = np.nonzero(start == big)
        start[ys[: len(ys) // 2], xs[: len(xs) // 2]] = 0
        rv.save_review(self.rdir, code, start, "AB", rv._now())
        areas = rv.cell_areas(self.out)
        self.assertEqual([r["cell"] for r in areas if r["origin"] == "edited"], [big])
        for r in areas:
            self.assertAlmostEqual(r["area_um2"], r["area_px"] * UM_PER_PX ** 2, delta=0.06)
        spots = rv.cells_to_trace(self.rdir, code, 4)
        self.assertEqual(spots, rv.cells_to_trace(self.rdir, code, 4))                 # same order again
        a = np.linspace(0, 2 * np.pi, 60)
        for rnd, r in ((1, 10), (2, 11)):
            for y, x in spots:
                text = ";".join(f"{y + r * np.sin(v):.2f} {x + r * np.cos(v):.2f}" for v in a)
                rv.write_checks(self.rdir, rv.read_checks(self.rdir) + [dict(
                    code=code, round=rnd, reviewer="AB", y=y, x=x, status="traced", outline=text)])
            if rnd == 1:
                self.assertEqual(rv.cells_to_trace(self.rdir, code, 4), [])
                self.assertEqual(len(rv.cells_to_repeat(self.rdir, "AB")[code]), len(spots))
        self.assertEqual(rv.cells_to_repeat(self.rdir, "AB"), {})
        g = rv.area_agreement(self.out)
        self.assertEqual(g["n"], len(spots))
        self.assertGreater(g["bias"], 0)                 # r=12 cells against r=10 traces
        self.assertGreater(g["repeat_bias"], 0)

    def test_next_code_skips_saved_tiles(self):
        rv.build_queue(self.out, n_tiles=3, audit_fraction=0, seed=0, progress=False)
        first = rv.next_code(self.rdir)
        t = rv.load_tile(self.rdir, first)
        rv.save_review(self.rdir, first, t["counted"], "WL", rv._now())
        self.assertNotEqual(rv.next_code(self.rdir), first)
        with open(self.rdir / "log.csv", newline="") as fh:
            (row,) = list(csv.DictReader(fh))
        self.assertEqual((row["removed"], row["added"]), ("0", "0"))


    def test_skip_takes_tiles_out_of_review_counts_and_training(self):
        import shutil
        import finetune
        rv.build_queue(self.out, n_tiles=4, audit_fraction=0.25, seed=1, progress=False)
        a, b, c = [q["code"] for q in rv.read_queue(self.rdir)]
        for code in (a, b):
            rv.save_review(self.rdir, code, rv.load_tile(self.rdir, code)["counted"], "WL", rv._now())
        self.assertEqual(len(rv.count_reviewed(self.out)), 2)
        self.assertEqual(rv.skip_tiles(self.out, [b, c], why="no stain, channel 1", reviewer="WL"), [b, c])
        self.assertEqual(rv.skip_tiles(self.out, [b], why="again"), [])                # already skipped
        self.assertEqual(rv.read_skips(self.rdir)[b]["why"], "no stain; channel 1")    # no commas for Fiji
        self.assertIsNone(rv.next_code(self.rdir))                                     # a saved, b and c skipped
        self.assertEqual([r["code"] for r in rv.count_reviewed(self.out)], [a])
        self.assertEqual([q["code"] for q in finetune._saved(self.rdir)], [a])
        with self.assertRaises(ValueError):
            rv.skip_tiles(self.out, ["T9999"], why="x")
        with self.assertRaises(ValueError):
            rv.skip_tiles(self.out, images=["no such retina"], why="x")
        self.assertEqual(rv.skip_tiles(self.out, [c], undo=True), [c])
        self.assertEqual(rv.next_code(self.rdir), c)
        self.assertEqual(sorted(rv.skip_tiles(self.out, images=["9001L"], why="all")), [a, c])
        # a skip made on a reviewer's copy comes back with merge
        rv.skip_tiles(self.out, [a, c], undo=True)
        copy = Path(self.tmp.name) / "copy" / "review"
        shutil.copytree(self.rdir, copy)
        rv.skip_tiles(copy, [c], why="torn")
        self.assertEqual(rv.merge_reviews(self.out, [copy])["skips"], 1)
        self.assertEqual(sorted(rv.read_skips(self.rdir)), [b, c])

    def test_status_counts_rounds_and_flags_what_to_check(self):
        rv.build_queue(self.out, n_tiles=4, audit_fraction=0.25, seed=1, progress=False)
        a, b, c = [q["code"] for q in rv.read_queue(self.rdir)]
        t = rv.load_tile(self.rdir, a)
        row = rv.save_review(self.rdir, a, t["counted"], "WL", rv._now(), undecided=4)   # saved at once
        rv.skip_tiles(self.out, [b], why="torn")
        old = rv.QUICK_MIN_CELLS
        rv.QUICK_MIN_CELLS = 1
        try:
            st = rv.review_status(self.out)
        finally:
            rv.QUICK_MIN_CELLS = old
        (g,) = st["rounds"].values()
        self.assertEqual((g["queued"], g["reviewed"], g["skipped"], g["open"]), (3, 1, 1, 1))
        self.assertEqual(g["open_codes"], [c])
        self.assertEqual(st["next"], c)
        self.assertEqual(st["images"]["9001L_a1"]["cells"], row["final_cells"])
        self.assertTrue(any("undecided" in w and a in w for w in st["warnings"]))
        self.assertTrue(any("saved" in w and a in w for w in st["warnings"]))
        text = rv.format_status(st)
        self.assertIn("torn", text)
        self.assertIn(f"Next open tile: {c}", text)
        # an image counted far below the others is flagged
        counts = self.out / "counts" / "image_counts.csv"
        rows = rv.tiling.read_csv_rows(counts)
        extra = [dict(rows[0], image=f"other{i}", cells_per_mm2_tissue=v) for i, v in enumerate((100, 120))]
        rv.tiling.write_csv_rows(counts, list(rows[0]), [dict(rows[0], cells_per_mm2_tissue=2)] + extra)
        self.assertTrue(any(w.startswith("9001L_a1: 2 cells/mm2") for w in rv.review_status(self.out)["warnings"]))


def tiling_int(v):
    return int(float(v or 0))


@unittest.skipIf(skimage is None, "scikit-image is not installed")
class TestOutlines(unittest.TestCase):
    """Two touching cells (r=12) in one outline, and one cell whose outline spills into background."""
    def setUp(self):
        self.img = np.full((200, 300), 10, np.uint8)
        self.yy, self.xx = np.mgrid[:200, :300]
        self.cells = [(60, 60), (60, 82), (140, 200)]
        for y, x in self.cells:
            r2 = (self.yy - y) ** 2 + (self.xx - x) ** 2
            self.img[r2 <= 144] = 180
            self.img[r2 <= 16] = 240
        self.lab = np.zeros(self.img.shape, np.uint32)
        self.lab[self.disc(60, 60) | self.disc(60, 82)] = 1
        self.lab[self.disc(140, 200)] = 2
        self.lab[128:152, 200:280] = 2

    def disc(self, y, x, r=12):
        return (self.yy - y) ** 2 + (self.xx - x) ** 2 <= r * r

    def model(self, points, is_cell):
        """Stand-in for micro-SAM: the true cell nearest to the positive point."""
        self.calls = getattr(self, "calls", []) + [(points, is_cell)]
        y, x = min(self.cells, key=lambda c: (c[0] - points[0][0]) ** 2 + (c[1] - points[0][1]) ** 2)
        return self.disc(y, x)

    def test_redraw_separates_two_cells(self):
        new, note = rv.redraw_object(self.img, self.lab, 60, 58, 24, self.model)
        self.assertTrue(new and note == "more")                    # the second cell is still an object
        self.assertEqual(list(self.calls[0][1]), [1, 0])  # and was given as "not this one"
        new2, note = rv.redraw_object(self.img, self.lab, 60, 84, 24, self.model)
        self.assertTrue(new2 and note == "")
        self.assertEqual(len(np.unique(self.lab)) - 1, 3)
        self.assertNotEqual(self.lab[60, 60], self.lab[60, 82])

    def test_redraw_says_when_it_took_both_cells(self):
        both = self.disc(60, 60) | self.disc(60, 82)
        self.assertEqual(rv.redraw_object(self.img, self.lab, 60, 60, 24, lambda p, c: both)[1], "both")

    def test_redraw_drops_background_and_adds_a_missed_cell(self):
        new, note = rv.redraw_object(self.img, self.lab, 140, 200, 24, self.model)
        self.assertEqual(note, "")
        self.assertEqual(int((self.lab == new).sum()), int(self.disc(140, 200).sum()))
        self.assertEqual(self.lab[140, 270], 0)
        self.lab[:] = 0
        self.assertTrue(rv.redraw_object(self.img, self.lab, 140, 200, 24, self.model)[0])

    def test_redraw_refuses_what_is_not_a_cell(self):
        before = self.lab.copy()
        for mask in (None, np.zeros(self.img.shape, bool), np.ones(self.img.shape, bool)):
            self.lab[:] = 0
            self.assertEqual(rv.redraw_object(self.img, self.lab, 140, 200, 24, lambda p, c, m=mask: m), (0, ""))
            self.assertFalse(self.lab.any())
        self.lab[:] = before
        self.assertEqual(rv.redraw_object(self.img, self.lab, 500, 500, 24, self.model), (0, ""))

    def test_flags(self):
        self.lab[self.disc(150, 60)] = 3
        flags = rv.flag_cells(self.lab, self.img, np.where(self.lab == 1, 1, 0), 24)
        self.assertEqual(flags[1], "large, two cells?")
        self.assertIn(2, flags)
        self.assertNotIn(3, flags)

    def test_outline_mask(self):
        a = np.linspace(0, 2 * np.pi, 200)
        text = ";".join(f"{60 + 12 * np.sin(v):.2f} {60 + 12 * np.cos(v):.2f}" for v in a)
        self.assertAlmostEqual(rv.outline_mask(text, self.img.shape).sum() / self.disc(60, 60).sum(), 1, delta=0.05)


class TestEdits(unittest.TestCase):
    def test_move_and_delete(self):
        src = np.zeros((10, 10), np.uint32)
        dst = np.zeros((10, 10), np.uint32)
        src[1:4, 1:4] = 7
        dst[5:8, 5:8] = 3
        self.assertEqual(rv.move_object(src, dst, 7), 4)
        self.assertEqual(src.max(), 0)
        self.assertEqual((dst == 4).sum(), 9)
        self.assertEqual(rv.move_object(src, dst, 7), 0)
        self.assertTrue(rv.delete_object(dst, 3))
        self.assertFalse(rv.delete_object(dst, 3))

    def test_pick_tiles_spreads_over_retinas_and_density(self):
        rows = []
        for s in ("A", "B", "C"):
            for k in range(20):
                rows.append(dict(sample=s, tile=f"{s}{k}", core_px=100, tissue_px=100 if k < 18 else 10,
                                 to_review=k % 10, skipped_empty="False"))
        picks = rv.pick_tiles(rows, n_tiles=10, audit_fraction=0.1, seed=3)
        self.assertEqual(len(picks), 10)
        audit = [r for r, p in picks if p == "audit"]
        self.assertEqual(len(audit), 1)
        self.assertEqual(int(audit[0]["to_review"]), 0)
        review = [r for r, p in picks if p == "review"]
        self.assertTrue(all(int(r["to_review"]) > 0 for r in review))
        self.assertEqual({r["sample"] for r in review}, {"A", "B", "C"})
        self.assertTrue(all(int(r["tile"][1:]) < 18 for r, _ in picks))        # tissue only
        spread = sorted(int(r["to_review"]) for r in review if r["sample"] == "A")
        self.assertGreater(spread[-1] - spread[0], 3)                          # sparse and dense

    @unittest.skipIf(skimage is None, "scikit-image is not installed")
    def test_split_keeps_a_single_cell_whole(self):
        img = np.zeros((80, 80), np.uint8)
        yy, xx = np.ogrid[:80, :80]
        m = (xx - 40) ** 2 + (yy - 40) ** 2 <= 12 ** 2
        img[m] = 200
        pieces = rv.split_object(img, m, 24)
        self.assertEqual(len(np.unique(pieces[pieces > 0])), 1)
        self.assertEqual(int((pieces > 0).sum()), int(m.sum()))


if __name__ == "__main__":
    unittest.main()
