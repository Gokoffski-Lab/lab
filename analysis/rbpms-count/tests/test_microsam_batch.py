"""micro-SAM batch counting, with a stand-in segmenter: no PyTorch, no model download, no real images.

The stand-in thresholds the window and labels connected blobs, which is enough to check what this
module is responsible for: reading planes, tiling, centroid ownership across tile borders, size
filtering, resuming, and folding tiles into one row per image.
"""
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

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import microsam_batch as mb  # noqa: E402

UM_PER_PX = 0.5


def fake_segment(window: np.ndarray) -> np.ndarray:
    """Connected components of `window > 100` (4-connected), by repeated min-propagation."""
    fg = window > 100
    lab = np.where(fg, np.arange(1, fg.size + 1).reshape(fg.shape), 0).astype(np.int64)
    big = np.iinfo(np.int64).max
    while True:
        cur = np.where(fg, lab, big)
        nb = cur.copy()
        nb[1:] = np.minimum(nb[1:], cur[:-1])
        nb[:-1] = np.minimum(nb[:-1], cur[1:])
        nb[:, 1:] = np.minimum(nb[:, 1:], cur[:, :-1])
        nb[:, :-1] = np.minimum(nb[:, :-1], cur[:, 1:])
        new = np.where(fg, nb, 0)
        if np.array_equal(new, lab):
            return new
        lab = new


def disc(img, cx, cy, r, value=3000):
    yy, xx = np.ogrid[: img.shape[0], : img.shape[1]]
    img[(xx - cx) ** 2 + (yy - cy) ** 2 <= r * r] = value


def synthetic(w=900, h=700):
    """Cells (r=12 px = 12 um across) on a grid that puts many centroids on or near the 256-px
    tile borders, plus debris (r=3, too small) and one clump (r=45, too large)."""
    img = np.full((h, w), 200, np.uint16)
    cells = []
    for cy in range(30, h - 20, 64):
        for cx in range(30, w - 20, 64):
            if 380 < cx < 560 and 380 < cy < 560:
                continue                                   # room for the clump
            cells.append((cx, cy))
    # exactly on inner core borders (256, 512) and on the last pixel row/column
    for cx, cy in [(256, 100), (512, 160), (100, 256), (768, 512), (w - 1, 300), (600, h - 1)]:
        cells.append((cx, cy))
    cells = [c for i, c in enumerate(cells)
             if all((c[0] - d[0]) ** 2 + (c[1] - d[1]) ** 2 > 30 ** 2 for d in cells[:i])]
    for cx, cy in cells:
        disc(img, cx, cy, 12)
    debris = [(62, 62), (190, 446), (830, 62)]
    for cx, cy in debris:
        disc(img, cx, cy, 3)
    disc(img, 470, 470, 45)
    return img, cells


@unittest.skipIf(tifffile is None, "tifffile is not installed")
class TestBatch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.data, self.out = root / "data", root / "out"
        (self.data / "9001L").mkdir(parents=True)
        self.img, self.cells = synthetic()
        tifffile.imwrite(self.data / "9001L" / "9001L_a1.tif", self.img, imagej=True,
                         resolution=(1 / UM_PER_PX, 1 / UM_PER_PX), metadata={"unit": "micron"})

    def tearDown(self):
        self.tmp.cleanup()

    def settings(self, **kw):
        base = dict(tile_px=256, save_overlays=True, save_labels=True)
        return mb.Settings(**{**base, **kw})

    def test_survey_reads_size_and_calibration(self):
        (row,) = mb.survey(self.data, self.settings())
        self.assertEqual((row["width_px"], row["height_px"]), (900, 700))
        self.assertAlmostEqual(row["um_per_px"], UM_PER_PX, places=4)
        self.assertEqual(row["tiles"], 4 * 3)
        self.assertEqual(row["problem"], "")

    def test_tiled_count_equals_untiled_count_equals_truth(self):
        tiled = mb.run(self.data, self.out / "tiled", self.settings(), segment=fake_segment, progress=False)
        whole = mb.run(self.data, self.out / "whole", self.settings(tile_px=0), segment=fake_segment,
                       progress=False)
        self.assertEqual(len(tiled), 1)
        self.assertEqual(tiled[0]["tiles"], 12)
        self.assertEqual(tiled[0]["cells"], len(self.cells))
        self.assertEqual(whole[0]["cells"], len(self.cells))
        self.assertEqual(tiled[0]["too_small"], 3)
        self.assertEqual(tiled[0]["too_large"], 1)
        self.assertEqual(tiled[0]["cut_by_window"], 0)
        # area from the cores = whole image, at the file's calibration
        self.assertEqual(tiled[0]["core_px"], 900 * 700)
        self.assertAlmostEqual(tiled[0]["area_mm2"], 900 * 700 * UM_PER_PX ** 2 / 1e6, places=6)
        # every kept cell is listed exactly once across all tiles
        kept = []
        for f in (self.out / "tiled" / "cells" / "9001L").glob("*.csv"):
            with open(f, newline="") as fh:
                kept += [(round(float(r["x_px"])), round(float(r["y_px"])))
                         for r in csv.DictReader(fh) if r["kept"] == "True"]
        self.assertEqual(len(kept), len(set(kept)))
        self.assertEqual(len(kept), len(self.cells))
        self.assertTrue(any((self.out / "tiled" / "overlays" / "9001L").glob("*.jpg")))
        # the label TIF covers the padded window and holds every object, numbered as the cells CSV
        labels = tifffile.imread(self.out / "tiled" / "labels" / "9001L" / "9001L_a1_r00c00.tif")
        with open(self.out / "tiled" / "counts" / "tiles.csv", newline="") as fh:
            t = next(r for r in csv.DictReader(fh) if r["tile"] == "9001L_a1_r00c00")
        self.assertEqual(labels.shape, (int(t["h"]), int(t["w"])))
        with open(self.out / "tiled" / "cells" / "9001L" / "9001L_a1_r00c00.csv", newline="") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(labels.max(), len(rows))
        for r in rows:
            x, y = float(r["x_px"]) - int(t["x0"]), float(r["y_px"]) - int(t["y0"])
            ys, xs = np.nonzero(labels == int(r["cell"]))
            self.assertAlmostEqual(xs.mean(), x, delta=0.1)
            self.assertAlmostEqual(ys.mean(), y, delta=0.1)
        self.assertEqual(sum(t_["status"] == "review_cluster" for t_ in self._all_cells("tiled")), 1)
        self.assertEqual(sum(t_["status"] == "rejected_small" for t_ in self._all_cells("tiled")), 3)
        self.assertEqual(sum(t_["status"] == "counted" for t_ in self._all_cells("tiled")), len(self.cells))
        self.assertEqual(tiled[0]["to_review"], 1)

    def _all_cells(self, run):
        out = []
        for f in (self.out / run / "cells" / "9001L").glob("*.csv"):
            with open(f, newline="") as fh:
                out += list(csv.DictReader(fh))
        return out

    def test_downsampling_keeps_the_count(self):
        rows = mb.run(self.data, self.out, self.settings(downsample=2), segment=fake_segment, progress=False)
        self.assertEqual(rows[0]["cells"], len(self.cells))

    def test_resume_counts_each_tile_once(self):
        part = mb.run(self.data, self.out, self.settings(), segment=fake_segment, limit_tiles=5,
                      progress=False)
        self.assertEqual(part, [])                            # image not complete yet: not folded
        calls = []

        def counting_segment(w):
            calls.append(1)
            return fake_segment(w)
        rows = mb.run(self.data, self.out, self.settings(), segment=counting_segment, progress=False)
        self.assertEqual(len(calls), 12 - 5)
        self.assertEqual(rows[0]["cells"], len(self.cells))
        with open(self.out / "counts" / "tiles.csv", newline="") as fh:
            tiles = [r["tile"] for r in csv.DictReader(fh)]
        self.assertEqual(len(tiles), len(set(tiles)), "a tile was counted twice")

    def test_changed_settings_need_a_new_folder(self):
        mb.run(self.data, self.out, self.settings(), segment=fake_segment, limit_tiles=1, progress=False)
        with self.assertRaises(ValueError):
            mb.run(self.data, self.out, self.settings(min_diameter_um=5), segment=fake_segment,
                   progress=False)
        rows = mb.run(self.data, self.out, self.settings(min_diameter_um=2), segment=fake_segment,
                      overwrite=True, progress=False)
        self.assertEqual(rows[0]["cells"], len(self.cells) + 3)    # debris now counts

    def test_failing_tile_is_logged_and_retried(self):
        def flaky(w):
            if not getattr(flaky, "failed", False):
                flaky.failed = True
                raise RuntimeError("out of memory")
            return fake_segment(w)
        rows = mb.run(self.data, self.out, self.settings(), segment=flaky, progress=False)
        self.assertEqual(rows, [])                                # one tile missing
        rows = mb.run(self.data, self.out, self.settings(), segment=fake_segment, progress=False)
        self.assertEqual(rows[0]["cells"], len(self.cells))

    def test_uncalibrated_image_has_no_density(self):
        tifffile.imwrite(self.data / "9001L" / "9001L_a1.tif", self.img)      # no resolution tags
        rows = mb.run(self.data, self.out, self.settings(default_um_per_px=UM_PER_PX),
                      segment=fake_segment, progress=False)
        self.assertEqual(rows[0]["cells"], len(self.cells))     # size limits used the default
        self.assertEqual(rows[0]["area_mm2"], "")
        self.assertEqual(rows[0]["cells_per_mm2"], "")

    def test_compare_with_fiji(self):
        mb.run(self.data, self.out, self.settings(), segment=fake_segment, progress=False)
        fiji = Path(self.tmp.name) / "fiji" / "counts"
        fiji.mkdir(parents=True)
        (fiji / "auto_counts.csv").write_text("sample,image,auto_count\n9001L,9001L_a1,99\n")
        (row,) = mb.compare_with_fiji(self.out, fiji.parent)
        self.assertEqual((row["microsam"], row["simple_rgc"], row["reviewed"]), (len(self.cells), 99, None))


class TestPlanes(unittest.TestCase):
    def test_channel_and_z_projection(self):
        arr = np.zeros((3, 2, 5, 4), np.uint16)                # Z C Y X
        arr[1, 1, 2, 3] = 7
        arr[2, 0, 0, 0] = 9
        plane = mb._pick_plane(arr, "ZCYX", channel=2)
        self.assertEqual(plane.shape, (5, 4))
        self.assertEqual(plane[2, 3], 7)
        self.assertEqual(plane[0, 0], 0)
        with self.assertRaises(ValueError):
            mb._pick_plane(arr, "ZCYX", channel=3)

    def test_rgb_samples_last(self):
        arr = np.zeros((5, 4, 3), np.uint8)
        arr[..., 1] = 4
        self.assertTrue((mb._pick_plane(arr, "YXS", channel=2) == 4).all())

    def test_bin_and_unbin(self):
        img = np.arange(35, dtype=np.uint8).reshape(5, 7)
        self.assertEqual(mb.bin_image(img, 2).shape, (3, 4))
        lab = np.array([[1, 2], [3, 0]])
        self.assertEqual(mb.unbin_labels(lab, 3, (5, 4)).shape, (5, 4))

    def test_implausible_pixel_size_is_unknown(self):
        self.assertIsNone(mb._plausible(352.8))                # 72 dpi
        self.assertIsNone(mb._plausible(0))
        self.assertEqual(mb._plausible("0.227"), 0.227)


class TestContrast(unittest.TestCase):
    def test_background_map_follows_slow_changes(self):
        win = np.full((200, 200), 20.0)
        win[:, 100:] = 80.0                                   # brighter right half
        win[40:50, 40:50] = 200.0                             # a cell does not lift its own background
        bg = mb.background_map(win, 100)
        self.assertEqual(bg[45, 45], 20.0)
        self.assertEqual(bg[45, 150], 80.0)

    def test_dim_objects_are_not_counted(self):
        win = np.full((120, 120), 30.0)
        labels = np.zeros((120, 120), np.int32)
        yy, xx = np.ogrid[:120, :120]
        bright = (xx - 30) ** 2 + (yy - 30) ** 2 <= 12 ** 2
        dim = (xx - 90) ** 2 + (yy - 90) ** 2 <= 12 ** 2
        labels[bright], win[bright] = 1, 150.0                 # 5x background
        labels[dim], win[dim] = 2, 36.0                        # 1.2x background: speckle
        m = mb.measure(labels, win, mb.background_map(win, 60))
        tile = mb.tiling.plan_tiles(mb.tiling.SourceImage("s", "i", width_px=120, height_px=120), 0)[0]
        cells, kept = mb.classify(m, tile, 0.5, mb.Settings(min_contrast=1.5))
        self.assertEqual([c["reason"] for c in cells], ["", "dim"])
        self.assertAlmostEqual(cells[0]["contrast"], 5.0, places=2)
        _, kept = mb.classify(m, tile, 0.5, mb.Settings(min_contrast=1.0))
        self.assertEqual(kept.tolist(), [True, True])

    def test_large_dim_objects_are_background_not_review(self):
        win = np.full((200, 200), 30.0)
        labels = np.zeros((200, 200), np.int32)
        yy, xx = np.ogrid[:200, :200]
        bright = (xx - 50) ** 2 + (yy - 50) ** 2 <= 40 ** 2          # 40 um across at 0.5 um/px
        dim = (xx - 150) ** 2 + (yy - 150) ** 2 <= 40 ** 2
        labels[bright], win[bright] = 1, 150.0                        # a bright cluster
        labels[dim], win[dim] = 2, 40.0                               # a dim background polygon
        m = mb.measure(labels, win, np.full(win.shape, 30.0, np.float32))
        tile = mb.tiling.plan_tiles(mb.tiling.SourceImage("s", "i", width_px=200, height_px=200), 0)[0]
        cells, _ = mb.classify(m, tile, 0.5, mb.Settings(max_diameter_um=30, min_contrast=2.5))
        self.assertEqual([c["status"] for c in cells], ["review_cluster", "rejected_background"])


if __name__ == "__main__":
    unittest.main()
