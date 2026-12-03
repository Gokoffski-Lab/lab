from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from acquisition.basler_camera import BaslerCamera
from acquisition.mock_camera import MockCamera
from acquisition.spinnaker_camera import SpinnakerCamera
from app.camera_factory import create_camera, create_cameras
from app.config import ConfigError, load_config

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.toml"


@pytest.fixture
def config():
    return load_config(CONFIG_PATH)


def test_default_config_uses_basler(config):
    assert all(c.backend == "basler" for c in config.cameras)
    assert isinstance(create_camera(config.cameras[0], config.capture), BaslerCamera)


def test_spinnaker_backend_still_selectable(config):
    cam_cfg = replace(config.cameras[0], backend="spinnaker")
    camera = create_camera(cam_cfg, config.capture)
    assert isinstance(camera, SpinnakerCamera)
    assert camera.serial == cam_cfg.serial


def test_mock_overrides_backend(config):
    cams = create_cameras(config.cameras, config.capture, mock=True)
    assert all(isinstance(c, MockCamera) for c in cams)


def test_mixed_vendor_rig(config):
    base = config.cameras[0]
    cams = create_cameras(
        (replace(base, name="lateral"), replace(base, name="top", backend="spinnaker")),
        config.capture,
    )
    assert [type(c) for c in cams] == [BaslerCamera, SpinnakerCamera]


def test_unknown_backend_rejected_by_config(tmp_path):
    text = CONFIG_PATH.read_text(encoding="utf-8").replace(
        'backend = "basler"', 'backend = "ids"'
    )
    bad = tmp_path / "config.toml"
    bad.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match="backend"):
        load_config(bad)
