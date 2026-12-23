"""The tracking log reads micro-SAM runs: counted images, queued and reviewed tiles, per retina.

Everything is synthetic text in a temporary folder: no images, no micro-SAM.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import rbpms  # noqa: E402
import tiling  # noqa: E402


def make_run(root: Path, name: str, *, updated_at: str, images, counted, queue, reviewed, summarised=()):
    """images: [(sample, image)]; counted: {(sample, image): (tiles_done, tiles)};
    queue: [(code, sample)]; reviewed: codes in review/log.csv; summarised: codes in reviewed_tiles.csv."""
    run = root / name
    (run / "counts").mkdir(parents=True)
    (run / "review").mkdir()
    (run / "counts" / "run.json").write_text(json.dumps({"updated_at": updated_at, "settings": {}}), encoding="utf-8")
    tiling.write_csv_rows(run / "counts" / "images.csv", ["sample", "image", "problem"],
                          [dict(sample=s, image=i, problem="") for s, i in images])
    tiling.write_csv_rows(run / "counts" / "image_counts.csv", ["sample", "image", "tiles", "tiles_done"],
                          [dict(sample=s, image=i, tiles=t, tiles_done=d) for (s, i), (d, t) in counted.items()])
    tiling.write_csv_rows(run / "review" / "queue.csv", ["code", "sample", "image", "tile"],
                          [dict(code=c, sample=s, image="a1", tile="t") for c, s in queue])
    tiling.write_csv_rows(run / "review" / "log.csv", ["code", "sample", "reviewer"],
                          [dict(code=c, sample="", reviewer="AB") for c in reviewed])
    if summarised:
        tiling.write_csv_rows(run / "review" / "reviewed_tiles.csv", ["code"], [dict(code=c) for c in summarised])
    return run


class TrackingMicroSam(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.data, self.out, self.tracking = root / "data", root / "output", root / "tracking"
        self.runs = root / "output-microsam"
        self.data.mkdir()
        self.tracking.mkdir()
        (self.tracking / "animals.csv").write_text(
            "animal,eyes,priority,requested,notes\n9100,L R,today,2026-12-01,\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_stages_from_a_run(self):
        make_run(self.runs, "hvit_b_cells_ais", updated_at="2026-12-20T10:00:00",
                 images=[("9100L", "a1"), ("9100L", "a2"), ("9100R", "b1"), ("9101L", "c1")],
                 counted={("9100L", "a1"): (4, 4), ("9100L", "a2"): (4, 4), ("9100R", "b1"): (2, 4),
                          ("9101L", "c1"): (1, 1)},
                 queue=[("T0001", "9100L"), ("T0002", "9100L"), ("T0003", "9101L")],
                 reviewed=["T0001", "T0003"], summarised=["T0003"])
        st = rbpms.update_log(self.data, self.out, tracking=self.tracking).set_index(["animal", "eye"])
        left, right, other = st.loc[("9100", "L")], st.loc[("9100", "R")], st.loc[("9101", "L")]
        self.assertEqual(left["pipeline"], "micro-SAM")
        self.assertEqual((int(left["images"]), int(left["counted"]), int(left["queued"]), int(left["reviewed"])),
                         (2, 2, 2, 1))
        self.assertTrue(left["stage"].startswith("5 reviewing (1 of 2 tiles)"))
        self.assertTrue(right["stage"].startswith("3 counting (0 of 1)"))
        self.assertTrue(other["stage"].startswith("7 done"))
        self.assertEqual(left["run"], "hvit_b_cells_ais")
        md = (self.tracking / "STATUS.md").read_text(encoding="utf-8")
        self.assertIn("micro-SAM runs read: 1 (hvit_b_cells_ais).", md)

    def test_reviewed_not_summarised_and_not_queued(self):
        make_run(self.runs, "r1", updated_at="2026-12-20T10:00:00",
                 images=[("9100L", "a1"), ("9100R", "b1")],
                 counted={("9100L", "a1"): (1, 1), ("9100R", "b1"): (1, 1)},
                 queue=[("T0001", "9100L")], reviewed=["T0001"])
        st = rbpms.update_log(self.data, self.out, tracking=self.tracking).set_index("eye")
        self.assertTrue(st.loc["L", "stage"].startswith("6 reviewed, run review.py count"))
        self.assertTrue(st.loc["R", "stage"].startswith("4 counted, review not queued"))

    def test_run_with_most_review_wins(self):
        make_run(self.runs, "old_reviewed", updated_at="2026-12-01T10:00:00",
                 images=[("9100L", "a1")], counted={("9100L", "a1"): (1, 1)},
                 queue=[("T0001", "9100L"), ("T0002", "9100L")], reviewed=["T0001", "T0002"],
                 summarised=["T0001", "T0002"])
        make_run(self.runs, "new_unreviewed", updated_at="2026-12-22T10:00:00",
                 images=[("9100L", "a1")], counted={("9100L", "a1"): (1, 1)},
                 queue=[("T0001", "9100L")], reviewed=[])
        st = rbpms.update_log(self.data, self.out, tracking=self.tracking).set_index("eye")
        self.assertEqual(st.loc["L", "run"], "old_reviewed (+1 more)")
        self.assertTrue(st.loc["L", "stage"].startswith("7 done"))

    def test_runs_named_explicitly_and_none(self):
        run = make_run(Path(self.tmp.name) / "crsp", "r1", updated_at="2026-12-20T10:00:00",
                       images=[("9100L", "a1")], counted={("9100L", "a1"): (1, 1)}, queue=[], reviewed=[])
        self.assertEqual(rbpms.find_microsam_runs([run]), [run])
        self.assertEqual(rbpms.find_microsam_runs(run.parent), [run])
        self.assertEqual(rbpms.find_microsam_runs(output=self.out), [])      # nothing beside output/
        st = rbpms.update_log(self.data, self.out, tracking=self.tracking, microsam=[]).set_index("eye")
        self.assertTrue(st.loc["L", "stage"].startswith("1 not mounted"))


if __name__ == "__main__":
    unittest.main()
