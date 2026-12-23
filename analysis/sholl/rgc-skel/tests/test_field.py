"""Whole-field mode on a fake .ims: convert -> somata -> tasks -> run-task -> collect."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import tifffile

sys.path.insert(0, str(Path(__file__).parent))
from synthetic import make_field, write_fake_ims  # noqa: E402

from rgcskel import field as fld  # noqa: E402
from rgcskel import load_config  # noqa: E402

pytest.importorskip("zarr")
pytest.importorskip("h5py")

VOX = (0.3, 0.3, 0.6)
PAD = 3


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    d = tmp_path_factory.mktemp("field")
    img, _, gt = make_field(d / "src", seed=0, voxel_xyz=VOX)
    ims = write_fake_ims(d / "fake.ims", tifffile.imread(img), VOX, channel=0, pad_z=PAD)
    cfg = load_config(None, field={"channel": 0, "level": 0, "chunks": [8, 64, 64], "tile_um": 50,
                                   "halo_um": 15, "box_radius_um": 40,
                                   # the synthetic field is noisy with a dense, bright dendrite slab, unlike
                                   # the flat deconvolved background the k*MAD rule is tuned for: fix it
                                   "soma": {"thr": 800}})
    fd = d / "f01"
    log = lambda *a: None  # noqa: E731
    fld.convert(ims, fd, channels=(0,), level=0, chunks=(8, 64, 64), log=log)
    somas = fld.detect_somata(fd, cfg, log=log)
    tasks = fld.make_tasks(fd, cfg, log=log)
    for i in range(len(tasks)):
        fld.run_task(fd, i, cfg, log=log)
    status = fld.collect(fd, log=log)
    return fd, gt, somas, tasks, status


def test_convert_metadata(run):
    fd = run[0]
    meta = fld.field_meta(fd)
    assert np.allclose(meta["voxel_size_um"], VOX)
    z0, z1 = meta["channels"]["0"]["z_valid"]
    assert z0 == PAD and z1 <= meta["shape_zyx"][0] - PAD      # padding planes trimmed


def test_three_somata_found_across_tiles(run):
    _, gt, somas, _, _ = run
    truth = []
    for p in gt.values():
        x, y, z = np.loadtxt(p, comments="#")[0, 2:5]
        truth.append((x, y))
    assert len(somas) == 3
    for x, y in truth:
        assert np.hypot(somas.x_um - x, somas.y_um - y).min() < 1.5


def test_every_task_produces_its_cell(run):
    fd, _, somas, tasks, status = run
    assert (status.status == "ok").all(), status
    morph = pd.read_csv(fd / "summary" / "morphometry.csv")
    assert sorted(morph.soma) == sorted(somas.label)
    # at least half the true cable of the matching synthetic cell (nearest true soma)
    for m in morph.itertuples():
        truth = {k: np.loadtxt(p, comments="#") for k, p in run[1].items()}
        k = min(truth, key=lambda k: np.hypot(*(truth[k][0, 2:4] - (m.soma_x_um, m.soma_y_um))))
        t = truth[k]
        idx = {int(r[0]): r for r in t}
        gt_cable = sum(np.linalg.norm(r[2:5] - idx[int(r[6])][2:5]) for r in t if int(r[6]) in idx)
        assert m.cable_length_um > 0.5 * gt_cable, (m.soma, m.cable_length_um, gt_cable)
    # summary SWCs are in field coordinates: the root sits on the detected soma
    for s in somas.itertuples():
        root = np.loadtxt(fd / "summary" / "cells" / f"soma_{s.label}.swc", comments="#")[0]
        assert np.hypot(root[2] - s.x_um, root[3] - s.y_um) < 3


def test_rerun_skips_finished_tasks(run):
    fd = run[0]
    cfg = load_config(None, field={"channel": 0})
    msgs = []
    fld.run_task(fd, 0, cfg, log=msgs.append)
    assert "skipping" in msgs[0]
