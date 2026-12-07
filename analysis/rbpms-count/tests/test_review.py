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

    def test_next_code_skips_saved_tiles(self):
        rv.build_queue(self.out, n_tiles=3, audit_fraction=0, seed=0, progress=False)
        first = rv.next_code(self.rdir)
        t = rv.load_tile(self.rdir, first)
        rv.save_review(self.rdir, first, t["counted"], "WL", rv._now())
        self.assertNotEqual(rv.next_code(self.rdir), first)
        with open(self.rdir / "log.csv", newline="") as fh:
            (row,) = list(csv.DictReader(fh))
        self.assertEqual((row["removed"], row["added"]), ("0", "0"))


def tiling_int(v):
    return int(float(v or 0))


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
