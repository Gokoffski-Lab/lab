"""Nerves touching other tissue: centerline re-centring (refine) and the micro-SAM outline plumbing.

micro-SAM itself is not run here (it needs PyTorch and downloaded weights); a stand-in segmenter that
knows the true nerve checks that the prompts are built and used correctly.
"""

from dataclasses import replace

import numpy as np
import pytest

from axq.tools.axon_density import AxonDensity, Params
from axq.tools.axon_density import straighten as st
from axq.tools.axon_density.outline_sam import prompts_along
from tests.synth import nerve

P = Params(distances_um=(250, 500, 750, 1000), auc_max_um=1000)
KEYS = [f"pct_pre_Post_{d}um" for d in (250, 500, 750, 1000)]


@pytest.fixture(scope="module")
def images():
    axons = nerve.make_axons()
    clean = nerve.curved(axons)
    return clean, nerve.touching(clean)


@pytest.fixture(scope="module")
def clean_run(images):
    tool = AxonDensity()
    simg, shapes = tool.suggest(images[0], P)
    return tool.run(simg, shapes, P)


def run(img, p):
    tool = AxonDensity()
    simg, shapes = tool.suggest(img, p)
    return simg, tool.run(simg, shapes, p)


def test_touching_tissue_breaks_plain_otsu(images, clean_run):
    """The failure this fixes: without refine, the 1000 um value is far off."""
    _, res = run(images[1], replace(P, refine=False))
    assert abs(res.metrics["pct_pre_Post_1000um"] - clean_run.metrics["pct_pre_Post_1000um"]) > 5


def test_refine_recovers_clean_values(images, clean_run):
    simg, res = run(images[1], P)
    for k in KEYS:
        assert res.metrics[k] == pytest.approx(clean_run.metrics[k], abs=3)
    # the straightened image is as narrow as the clean nerve's, not widened by the blob
    clean_simg, _ = run(images[0], P)
    assert simg.shape[1] <= clean_simg.shape[1] + 10


def test_refine_does_not_change_clean_nerve(images):
    _, on = run(images[0], P)
    _, off = run(images[0], replace(P, refine=False))
    for k in KEYS:
        assert on.metrics[k] == pytest.approx(off.metrics[k], abs=1.5)


def test_prompts_point_at_nerve_and_away_from_tissue(images):
    clean, touching = images
    truth = st.nerve_mask(clean.data.mean(0), 5)
    mask = st.nerve_mask(touching.data.mean(0), 5)
    pts, normals = st.centerline(mask)
    pts, normals, up, down = st.refine_centerline(mask, pts, normals)
    prompts, _ = prompts_along(mask, pts, normals, up, down, piece_px=3 * np.median(up + down))
    pos = np.vstack([pr["points"][pr["labels"] == 1] for pr in prompts]).astype(int)
    neg = np.vstack([pr["points"][pr["labels"] == 0] for pr in prompts]).astype(int)
    assert truth[pos[:, 0], pos[:, 1]].all()
    assert len(neg) > 0 and not truth[neg[:, 0], neg[:, 1]].any()


def test_microsam_outline_with_stand_in(images, clean_run, monkeypatch):
    clean, touching = images
    truth = st.nerve_mask(clean.data.mean(0), 5)
    calls = []

    def oracle(p):
        def seg(image, prompts):
            calls.append(len(prompts))
            from skimage.transform import resize

            t = resize(truth, image.shape, order=0, anti_aliasing=False, preserve_range=True).astype(bool)
            return [t] * len(prompts)

        return seg

    monkeypatch.setattr(st, "segmenter", oracle)
    _, res = run(touching, replace(P, outline="microsam"))
    assert calls and calls[0] > 3
    for k in KEYS:
        assert res.metrics[k] == pytest.approx(clean_run.metrics[k], abs=3)
