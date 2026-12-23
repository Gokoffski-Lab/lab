"""End-to-end test on a synthetic field with three RGCs, two with overlapping arbors.

Run:  pytest -q tests/        (about 20 s)
"""
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).parent))
from evaluate import evaluate  # noqa: E402
from synthetic import make_field  # noqa: E402

from rgcskel import load_config, run_field  # noqa: E402


@pytest.fixture(scope="module")
def field(tmp_path_factory):
    d = tmp_path_factory.mktemp("synthetic")
    img, somas, gt = make_field(d, seed=0)
    return d, img, somas, gt


def _run(field, **assign):
    d, img, somas, gt = field
    cfg = load_config(None, voxel_size_um=[0.3, 0.3, 0.6])
    cfg["assign"].update(assign)
    out = d / ("out_" + "_".join(f"{k}{v}" for k, v in assign.items()) if assign else d / "out")
    run_field(img, cfg, out, soma_labels_path=somas, log=lambda *a: None)
    return out / img.stem, evaluate(out / img.stem, gt)


def test_outputs_exist(field):
    res, _ = _run(field)
    for name in ("morphometry.csv", "sholl.csv", "qc.png", "run.json", "foreground.tif"):
        assert (res / name).exists(), name
    morph = pd.read_csv(res / "morphometry.csv")
    assert sorted(morph.soma) == [1, 2, 3]
    assert (morph.somata_in_cluster == 3).all()     # all three share one arbor cluster


def test_accuracy_ecut(field):
    _, score = _run(field)
    assert score.recall.mean() > 0.80
    assert score.purity.mean() > 0.80
    assert score.sholl_mae.mean() < 2.5


def test_ecut_beats_geodesic_baseline_on_purity(field):
    _, ecut = _run(field)
    _, base = _run(field, baseline=True)
    assert ecut.purity.mean() > base.purity.mean()
