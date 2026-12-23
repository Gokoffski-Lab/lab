"""Small fields by profile, counts corrected from them, run pages, and the fine-tuning export. No model needed."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import finetune as ft  # noqa: E402
import microsam_batch as mb  # noqa: E402
import review as rv  # noqa: E402
import run_card  # noqa: E402
import tiling  # noqa: E402


def disc(lab, y, x, r, i):
    yy, xx = np.ogrid[:lab.shape[0], :lab.shape[1]]
    lab[(yy - y) ** 2 + (xx - x) ** 2 <= r * r] = i


class Fields(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run = Path(self.tmp.name) / "data-run" / "model"
        import tifffile
        data = Path(self.tmp.name) / "data" / "S1"
        data.mkdir(parents=True)
        rng = np.random.default_rng(0)
        img = rng.integers(8, 14, (2400, 2400)).astype(np.uint8)
        self.cells = np.zeros(img.shape, np.int32)
        for i, (y, x) in enumerate([(y, x) for y in range(40, 2380, 80) for x in range(40, 1180, 80)], 1):   # left half only
            disc(self.cells, y, x, 9, i)
        img[self.cells > 0] = 200
        tifffile.imwrite(data / "a.tif", img, resolution=(1.0, 1.0), imagej=True, metadata={"unit": "micron"})
        self.seg = lambda win: self._labels(win)
        mb.run(data.parent, self.run, mb.Settings(tile_px=1200, refine=False), segment=self.seg, progress=False)

    def _labels(self, win):
        from scipy import ndimage as ndi
        return ndi.label(win > 100)[0]

    def tearDown(self):
        self.tmp.cleanup()

    def _review(self, drop=0):
        for q in rv.read_queue(self.run / "review"):
            t = rv.load_tile(self.run / "review", q["code"])
            lab = rv.start_labels(t)
            for i in rv.owned(lab, t["tile"])[:drop]:
                lab[lab == i] = 0
            rv.save_review(self.run / "review", q["code"], lab, "X", "2026-01-01 00:00:00")

    def test_fields_vary_and_count_every_cell_once(self):
        new = rv.build_fields(self.run, 99, progress=False)
        self.assertGreater(len({q["profile"] for q in new}), 1)
        self.assertIn("no cells", {q["profile"] for q in new})
        total = sum(tiling._as_int(r["cells"]) for r in rv.tile_rows(self.run))
        self.assertEqual(sum(q["auto_cells"] for q in new), total)
        owned = sum(len(rv.owned(t["counted"], t["tile"])) for q in new for t in [rv.load_tile(self.run / "review", q["code"])])
        self.assertEqual(owned, total)                       # the fields' borders neither lose nor repeat a cell
        self.assertEqual(rv.build_fields(self.run, 99, progress=False), [])      # nothing is queued twice

    def test_first_fields_cover_every_profile(self):
        kinds = {q["profile"] for q in rv.build_fields(self.run, 99, progress=False)}
        for f in (self.run / "review").glob("queue.csv"):
            f.unlink()
        self.assertEqual({q["profile"] for q in rv.build_fields(self.run, len(kinds), progress=False)}, kinds)

    def test_estimate(self):
        rv.build_fields(self.run, 99, progress=False)
        self._review()
        (e,) = rv.estimate_counts(self.run)
        self.assertEqual((e["estimate"], e["low"], e["high"]), (e["auto_cells"],) * 3)
        n = sum(tiling._as_int(q["auto_cells"]) > 0 for q in rv.read_queue(self.run / "review"))
        self._review(drop=1)                                 # every field with cells loses one: all fields seen, so exact
        (e,) = rv.estimate_counts(self.run)
        self.assertEqual((e["estimate"], e["low"]), (e["auto_cells"] - n, e["auto_cells"] - n))

    def test_run_page_keeps_notes(self):
        page = self.run / "RUN.md"                           # written by the batch run itself
        self.assertIn("| tile_px | 1200 |", page.read_text())
        page.write_text(page.read_text() + "my own note\n")
        rv.build_fields(self.run, 3, progress=False)
        self._review()
        run_card.write_card(self.run)
        self.assertIn("my own note", page.read_text())
        self.assertIn("3 of 3 reviewed", page.read_text())

    def test_triage_and_export(self):
        out = Path(self.tmp.name) / "training"
        rv.build_fields(self.run, 99, progress=False)
        self._review()
        self.assertEqual(ft.triage(out, [self.run]), [])     # nothing was redrawn
        q = max(rv.read_queue(self.run / "review"), key=lambda q: int(q["auto_cells"]))
        t = rv.load_tile(self.run / "review", q["code"])
        lab = t["corrected"].copy()
        y0, x0, y1, x1 = t["core"]
        a, b = [i for i in rv.owned(lab, t["tile"])][:2]
        for i, r in ((a, 11), (b, 30)):                      # one redrawn as a cell, one far too large
            ys, xs = np.nonzero(lab == i)
            lab[lab == i] = 0
            disc(lab, int(ys.mean()), int(xs.mean()), r, i)
        rv.save_review(self.run / "review", q["code"], lab, "X", "2026-01-01 00:00:00")
        rows = {int(r["cell"]): r for r in ft.triage(out, [self.run])}
        self.assertEqual((rows[a]["suggested"], rows[b]["suggested"]), ("use", "check"))
        info = ft.export(out)
        self.assertGreater(info["crops_left_out"]["outline skipped"], 0)
        traces = tiling.read_csv_rows(out / "traces.csv")
        for r in traces:
            r["decision"] = "use"
        tiling.write_csv_rows(out / "traces.csv", ft.TRACE_COLUMNS, traces)
        ft.triage(out, [self.run])                           # decisions survive a second triage
        self.assertEqual(ft.export(out)["crops_left_out"]["outline skipped"], 0)
        with self.assertRaises(SystemExit):
            ft.export(out, hold_out=["a"])                   # the only image is held out: nothing left
        im, lb = (sorted((out / "train" / k).glob("*.tif")) for k in ("images", "labels"))
        self.assertEqual([f.name for f in im], [f.name for f in lb])
        self.assertEqual(rv._read_tif(lb[0]).shape, (512, 512))

    def test_cells_of_the_next_field_are_not_background(self):
        t = dict(corrected=np.zeros((20, 20), np.uint32), neighbours=np.zeros((20, 20), np.uint32))
        t["corrected"][2:6, 2:6] = 1
        t["neighbours"][5:12, 5:12] = 1
        lab = ft.training_labels(t)
        self.assertEqual((lab[3, 3], lab[5, 5], lab[10, 10]), (1, 1, 2))

    def test_score(self):
        rv.build_fields(self.run, 99, progress=False)
        self._review(drop=1)
        rows = ft.score(self.run, self.run)
        n = sum(r["found"] > 0 for r in rows)
        self.assertEqual(sum(r["found"] for r in rows) - sum(r["reviewed"] for r in rows), n)
        self.assertEqual(sum(r["matched"] for r in rows), sum(r["reviewed"] for r in rows))


if __name__ == "__main__":
    unittest.main()
