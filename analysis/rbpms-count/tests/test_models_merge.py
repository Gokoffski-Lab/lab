"""Shared model versions (release, promote, names in runs) and merging reviews done on copies."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import microsam_batch as mb  # noqa: E402
import models  # noqa: E402
import review as rv  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_fields_finetune as tff  # noqa: E402

try:
    import torch
except ImportError:
    torch = None


@unittest.skipIf(torch is None, "needs PyTorch")
class Models(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.shared = root / "shared"
        ck = root / "training" / "checkpoints" / "t1"
        ck.mkdir(parents=True)
        torch.save(dict(model_state={"w": torch.ones(3)}, decoder_state={"d": torch.zeros(2)},
                        optimizer_state={"big": torch.ones(1000)}, iteration=5), ck / "best.pt")
        (ck / "MODEL.md").write_text("# Fine-tuned micro-SAM: t1\n\n| Setting | Value |\n|---|---|\n| start_model | hvit_b_cells |\n")
        (root / "training" / "export.json").write_text(json.dumps(dict(trained_on=["L1"], hold_out=[], train_crops=9)))   # a later export
        (ck / "training.json").write_text(json.dumps(dict(start_model="hvit_b_cells", trained_on=["L1", "L7"], hold_out=["L5"],
                                                          train_crops=63)))
        self.ck = ck
        self.env = mock.patch.dict(os.environ, {models.ENV: str(self.shared)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_release_promote_resolve(self):
        row = models.release(self.ck, "rgc-v1", note="round 1")
        self.assertEqual((row["base_model"], row["trained_from"], row["held_out"], row["crops"]), ("hvit_b_cells", "L1;L7", "L5", 63))
        state = torch.load(self.shared / "rgc-v1" / "model.pt", weights_only=False)
        self.assertEqual(set(state), {"model_state", "decoder_state"})          # no optimizer
        with self.assertRaises(FileExistsError):
            models.release(self.ck, "rgc-v1")                                   # versions are never replaced
        with self.assertRaises(FileNotFoundError):
            models.resolve("current")                                           # nothing promoted yet
        models.promote("rgc-v1", "X", "first")
        self.assertEqual(models.resolve("current"), str(self.shared / "rgc-v1" / "model.pt"))
        self.assertEqual(models.describe("rgc-v1")["checkpoint_sha256"], row["sha256"])
        self.assertEqual(models.resolve(str(self.ck / "best.pt")), str(self.ck / "best.pt"))   # paths pass through
        with open(self.shared / "rgc-v1" / "model.pt", "ab") as fh:
            fh.write(b"x")
        with self.assertRaises(ValueError):                                     # a changed file is caught
            models.describe("rgc-v1")

    def test_run_pins_current(self):
        models.release(self.ck, "rgc-v1")
        models.promote("rgc-v1", "X", "first")
        import numpy as np
        import tifffile
        data = Path(self.tmp.name) / "data" / "S1"
        data.mkdir(parents=True)
        tifffile.imwrite(data / "a.tif", np.zeros((300, 300), np.uint8))
        out = Path(self.tmp.name) / "run"
        mb.run(data.parent, out, mb.Settings(tile_px=300, refine=False, checkpoint="current"),
               segment=lambda w: np.zeros(w.shape, np.int32), progress=False)
        info = json.loads((out / "counts" / "run.json").read_text())
        self.assertEqual(info["settings"]["checkpoint"], "rgc-v1")              # not "current"
        self.assertEqual(info["checkpoint_version"], "rgc-v1")
        self.assertEqual(len(info["checkpoint_sha256"]), 64)


class Merge(unittest.TestCase):
    setUp, tearDown, _labels = tff.Fields.setUp, tff.Fields.tearDown, tff.Fields._labels

    def test_two_reviewers_on_copies(self):
        rdir = self.run / "review"
        rv.build_fields(self.run, 4, progress=False)
        codes = [q["code"] for q in rv.read_queue(rdir)]
        a, b = Path(self.tmp.name) / "A", Path(self.tmp.name) / "B"
        shutil.copytree(rdir, a)
        shutil.copytree(rdir, b)
        self.assertTrue((a / "run.json").exists())                              # the copy knows the run's settings
        for copy, code, who, when in ((a, codes[0], "A", "2026-01-01 00:00:00"), (b, codes[1], "B", "2026-01-02 00:00:00"),
                                      (b, codes[0], "B", "2025-12-31 00:00:00")):
            t = rv.load_tile(copy, code)
            with mock.patch.object(rv, "_now", return_value=when):
                rv.save_review(copy, code, rv.start_labels(t), who, when)
            rv.write_checks(copy, rv.read_checks(copy) + [dict(code=code, round=1, reviewer=who, saved_at=when, y=1, x=2,
                                                                status="traced", hand_px=10, outline="")])
        g = rv.merge_reviews(self.run, [a, b])
        self.assertEqual((g["tiles"], g["older_skipped"], g["traces"]), (2, 1, 3))
        rows = {r["code"]: r for r in rv.count_reviewed(self.run)}
        self.assertEqual(set(rows), set(codes[:2]))
        self.assertEqual(rows[codes[0]]["reviewer"], "A")                       # the newer save of a twice-done tile
        self.assertEqual(rv.merge_reviews(self.run, [a, b])["tiles"], 0)        # merging again adds nothing
        other = Path(self.tmp.name) / "C"
        shutil.copytree(rdir, other)
        q = rv.read_queue(other)
        q[0]["tile"] = "elsewhere"
        rv.tiling.write_csv_rows(other / "queue.csv", rv.QUEUE_COLUMNS, q)
        with self.assertRaises(ValueError):                                     # a different queue is refused
            rv.merge_reviews(self.run, [other])


if __name__ == "__main__":
    unittest.main()
