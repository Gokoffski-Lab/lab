"""Automatic outline correction and the Imaris comparison, with a stand-in model: no PyTorch."""
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

try:
    import skimage
    import tifffile
except ImportError:                                   # pragma: no cover
    skimage = None

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
for p in (SCRIPTS, Path(__file__).resolve().parent):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import compare_imaris as ci  # noqa: E402
import microsam_batch as mb  # noqa: E402
import refine as rf  # noqa: E402

UM = 0.9


@unittest.skipIf(skimage is None, "scikit-image is not installed")
class TestRefine(unittest.TestCase):
    """1 = two saturated touching cells, 2 = a cell whose outline spills, 3 = a good cell,
    4 = one big smooth cell, 5 = a bright vessel (the model finds nothing there)."""

    def setUp(self):
        self.yy, self.xx = np.mgrid[:400, :500]
        self.truth = [(100, 80, 13), (100, 103, 13), (100, 250, 12), (250, 80, 12), (250, 200, 19)]
        self.img = np.full((400, 500), 8, np.uint8)
        for c in self.truth:
            self.img[self.disc(*c)] = 255
        self.lab = np.zeros(self.img.shape, np.int64)
        self.lab[self.disc(100, 80, 14) | self.disc(100, 103, 14)] = 1
        self.lab[self.disc(100, 250, 14)] = 2
        self.lab[94:104, 250:300] = 2
        self.lab[self.disc(250, 80, 13)] = 3
        self.lab[self.disc(250, 200, 20)] = 4
        vessel = np.abs(self.xx - 350 - 14 * np.sin((self.yy - 200) / 9)) < 4
        vessel &= (self.yy > 200) & (self.yy < 300)
        self.img[vessel] = 200
        self.lab[vessel] = 5

    def disc(self, y, x, r):
        return (self.yy - y) ** 2 + (self.xx - x) ** 2 <= r * r

    def model(self, points, is_cell):
        hit = [self.disc(*c) for c in self.truth if self.disc(*c)[tuple(points[0].astype(int))]]
        return hit[0] if hit else None

    def run_it(self, model=None):
        return rf.refine(self.img, self.lab, [1, 2, 3, 4, 5], UM, model or self.model)

    def test_each_case(self):
        out, outline, check = self.run_it()
        self.assertEqual(len(np.unique(out)) - 1, 6)                       # the pair became two
        self.assertNotEqual(out[100, 75], out[100, 108])
        self.assertEqual({outline[int(out[100, 75])], outline[int(out[100, 108])]}, {"split"})
        self.assertEqual(outline[2], "redrawn")
        self.assertEqual(out[99, 290], 0)                                  # the spill is gone
        self.assertNotIn(3, outline)
        np.testing.assert_array_equal(out == 3, self.lab == 3)
        self.assertEqual(outline[4], "large")
        self.assertEqual(check, {5: "not a cell"})

    def test_bad_answers_change_nothing(self):
        whole = np.ones(self.img.shape, bool)
        for m in (lambda p, c: None, lambda p, c: whole, lambda p, c: ~whole):
            out, outline, check = self.run_it(m)
            np.testing.assert_array_equal(out, self.lab)
            self.assertEqual(outline, {4: "large"})
            self.assertEqual(set(check), {1, 2, 5})

    def test_a_left_out_second_cell_is_not_lost(self):
        self.img[self.disc(100, 103, 13)] = 160                            # dimmer partner
        one = lambda p, c: self.disc(100, 80, 13) if p[0][1] < 91 else None
        out, _, check = self.run_it(one)
        self.assertIn(1, check)
        np.testing.assert_array_equal(out == 1, self.lab == 1)

    def test_batch_run_and_refining_an_old_run(self):
        prompt = lambda image, p, c: self.model(p, c)
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "data" / "1001L").mkdir(parents=True)
            tifffile.imwrite(d / "data" / "1001L" / "a.tif", self.img, resolution=(1 / UM, 1 / UM),
                             imagej=True, metadata={"unit": "um"})
            seg = lambda w: self.lab[: w.shape[0], : w.shape[1]]
            base = dict(tile_px=0, min_contrast=2.5, norm_percentiles=(0, 100))
            old, = mb.run(d / "data", d / "old", mb.Settings(refine=False, **base), segment=seg, progress=False)
            new, = mb.run(d / "data", d / "new", mb.Settings(**base), prompt=prompt, labels_from=d / "old", progress=False)
            self.assertEqual((old["cells"], new["cells"]), (2, 5))         # old: cell 3 and the vessel
            rows = {r["outline"] + r["check"]: r["status"] for r in
                    mb.tiling.read_csv_rows(next((d / "new" / "cells" / "1001L").glob("*.csv")))}
            self.assertEqual(rows["autonot a cell"], "rejected_background")
            self.assertEqual(rows["large"], "counted")
            with self.assertRaises(ValueError):                            # never mixed in one folder
                mb.run(d / "data", d / "old", mb.Settings(**base), segment=seg, progress=False)


@unittest.skipIf(skimage is None, "scipy is not installed")
class TestImaris(unittest.TestCase):
    def test_incomplete_spots_do_not_count_against_the_cells(self):
        g = np.array([[x, y] for x in range(50, 2000, 100) for y in range(50, 2000, 100)], float)
        left = g[g[:, 0] < 1000]                                           # Imaris used on one half only
        res, partner, cov = ci.compare(g, np.r_[left + 3, [[20.0, 900.0]]], 1.0)
        self.assertEqual((res["matched"], res["found"]), (200, round(200 / 201, 3)))
        self.assertEqual((res["confirmed"], res["cells_covered"]), (1.0, 200))
        self.assertEqual(partner[-1], -1)

    def test_one_spot_one_cell(self):
        self.assertEqual((ci.match(np.array([[0.0, 0], [2, 0]]), np.array([[1.0, 0]]), 5) >= 0).sum(), 1)

    def test_read_spots(self):
        try:
            import h5py
        except ImportError:
            self.skipTest("h5py is not installed")
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "x.ims"
            with h5py.File(f, "w") as h:
                g = h.create_group("DataSetInfo/Image")
                for k, v in dict(X="1000", Y="500", ExtMin0="100", ExtMax0="600", ExtMin1="-50", ExtMax1="200").items():
                    g.attrs[k] = np.frombuffer(v.encode(), "S1")
                s = np.zeros(1, [("ID", "i8"), ("PositionX", "f4"), ("PositionY", "f4"), ("PositionZ", "f4"), ("Radius", "f4")])
                s["PositionX"], s["PositionY"] = 350, 75
                h.create_dataset("Scene8/Content/Points0/Spot", data=s)
            info, spots = ci.read_spots(f)
            self.assertEqual((info["width"], info["um_per_px"]), (1000, 0.5))
            np.testing.assert_allclose(spots["Points0"], [[500, 250]])


if __name__ == "__main__":
    unittest.main()
