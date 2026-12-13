from dataclasses import replace
from pathlib import Path

import pytest

from app.config import CameraConfig, ConfigError, load_config, validate_cameras

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.toml"


def _cams(*specs):
    return tuple(
        CameraConfig(serial=f"SN{i}", name=name, user_set="UserSet1", backend="basler", role=role)
        for i, (name, role) in enumerate(specs)
    )


def _write(tmp_path, text):
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_shipped_config_is_a_3_camera_master_slave_basler_rig():
    config = load_config(CONFIG_PATH)
    assert [c.name for c in config.cameras] == ["top", "left", "right"]
    assert [c.role for c in config.cameras] == ["master", "slave", "slave"]
    assert all(c.backend == "basler" for c in config.cameras)
    assert config.capture.fps == 60
    assert config.sync.tolerance_ms > 0
    assert config.sync.require_trigger_verified is True
    assert config.active_paradigm == "ferret"
    assert set(config.reason_code_labels) >= set(config.keymap.values())
    assert config.storage.modality == "video"
    assert config.storage.max_trials_per_session == 99
    assert config.encoder.codec == "h264_qsv"
    assert config.encoder.fallback_codec == "libx264"


def test_per_camera_codec_override():
    config = load_config(CONFIG_PATH)
    cam = replace(config.cameras[0], codec="libx264")
    assert config.codec_for(cam) == "libx264"
    assert config.codec_for(config.cameras[1]) == "h264_qsv"


def test_rejects_missing_top_level_key(tmp_path):
    with pytest.raises(ConfigError):
        load_config(_write(tmp_path, "[app]\nversion = '0.1'\nrig_id = 'r'\n"))


def test_rejects_missing_sync_table(tmp_path):
    text = CONFIG_PATH.read_text(encoding="utf-8").replace("[sync]", "[not_sync]")
    with pytest.raises(ConfigError, match="sync"):
        load_config(_write(tmp_path, text))


def test_rejects_camera_without_role(tmp_path):
    text = CONFIG_PATH.read_text(encoding="utf-8").replace('role = "slave"\n', "", 1)
    with pytest.raises(ConfigError, match="role"):
        load_config(_write(tmp_path, text))


def test_rejects_trial_limit_above_two_digits(tmp_path):
    text = CONFIG_PATH.read_text(encoding="utf-8").replace("max_trials_per_session = 99", "max_trials_per_session = 100")
    with pytest.raises(ConfigError, match="max_trials_per_session"):
        load_config(_write(tmp_path, text))


def test_valid_rigs():
    validate_cameras(_cams(("top", "master"), ("left", "slave"), ("right", "slave")))
    validate_cameras(_cams(("top", "external"), ("left", "external"), ("right", "external")))
    validate_cameras(_cams(("top", "master")))


@pytest.mark.parametrize(
    "specs, match",
    [
        ((), "at least one"),
        ((("top", "master"), ("left", "master")), "exactly one 'master'"),
        ((("top", "slave"), ("left", "slave")), "exactly one 'master'"),
        ((("top", "master"), ("left", "external")), "mix of 'external'"),
        ((("top", "master"), ("top", "slave")), "duplicate camera name"),
        ((("top_view", "master"),), "letters and digits"),
        ((("top", "leader"),), "role"),
    ],
)
def test_invalid_rigs(specs, match):
    with pytest.raises(ConfigError, match=match):
        validate_cameras(_cams(*specs))


def test_rejects_duplicate_serials():
    cams = _cams(("top", "master"), ("left", "slave"))
    cams = (cams[0], replace(cams[1], serial=cams[0].serial))
    with pytest.raises(ConfigError, match="duplicate camera serial"):
        validate_cameras(cams)
