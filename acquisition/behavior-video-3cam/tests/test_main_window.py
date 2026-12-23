"""End-to-end with mock cameras: `python -m app --mock` minus the event loop.
Setup form -> preflight -> session lock -> 3-camera trial -> end session ->
review screen."""

from __future__ import annotations

import time

from app.__main__ import build_window, parse_args
from app.config import load_config
from behavior_schema.session_metadata import SessionMetadata

from helpers import make_config, wait_until

from pathlib import Path

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.toml"


def _start_session(window, animal_id="F000"):
    setup = window.setup_screen
    setup.criticals = []
    setup._show_warning = lambda title, text: setup.criticals.append((title, text))
    setup._show_critical = lambda title, text: setup.criticals.append((title, text))
    setup.animal_id_edit.setText(animal_id)
    setup.start_button.click()
    return setup


def test_mock_app_runs_a_full_3_camera_session(qapp, tmp_path):
    config = make_config(tmp_path)
    window = build_window(config, mock=True, probe_encoders=False)
    try:
        setup = _start_session(window)
        assert setup.criticals == []
        assert setup.is_locked
        controller = window.session_controller
        assert controller is not None
        session_dir = controller.session_dir
        assert session_dir == tmp_path / "amblyopia-ferret" / f"sub-F000_ses-{setup.date_label.text()}"

        meta = SessionMetadata.read_json(session_dir / "session_metadata.json")
        assert [c.serial for c in meta.cameras] == ["SN000", "SN001", "SN002"]
        assert all(c.user_set_verified for c in meta.cameras)
        assert "top=libx264" in meta.ffmpeg_encoder

        rig = controller.rig
        assert wait_until(lambda: all(c.controller.frames_received > 10 for c in rig.cameras))
        controller.toggle_trial()
        time.sleep(0.3)
        controller.toggle_trial()
        assert len(list(session_dir.glob("*.mp4"))) == 3

        window.end_session()
        assert not rig.is_streaming
        assert window.stack.currentWidget() is window.review_screen
        assert window.review_screen.table.rowCount() == 1
        assert (session_dir / "acquisition.log").read_text(encoding="utf-8")
    finally:
        window.close()


def test_preflight_failure_blocks_session(qapp, tmp_path):
    from dataclasses import replace

    config = make_config(tmp_path)
    config = replace(config, storage=replace(config.storage, min_free_gb=1e9))
    window = build_window(config, mock=True, probe_encoders=False)
    try:
        setup = _start_session(window)
        assert setup.criticals and setup.criticals[0][0] == "Preflight failed"
        assert window.session_controller is None
        assert not setup.is_locked
    finally:
        window.close()


def test_shipped_config_builds_in_mock_mode(qapp):
    window = build_window(load_config(CONFIG_PATH), mock=True, probe_encoders=False)
    try:
        assert len(window._rig.cameras) == 3
        assert "3 cameras" in window.windowTitle()
    finally:
        window.close()


def test_cli_flags():
    args = parse_args(["--mock"])
    assert args.mock is True


def test_end_session_without_trials_leaves_no_way_to_record(qapp, tmp_path):
    window = build_window(make_config(tmp_path), mock=True, probe_encoders=False)
    try:
        _start_session(window)
        screen = window.recording_screen
        window.end_session()
        assert not window.session_controller.rig.is_streaming
        assert not screen.isEnabled()
        assert not screen._timer.isActive()
        assert not window.end_button.isEnabled()
        assert "no trials" in screen.message_label.text()
    finally:
        window.close()


def test_rig_start_failure_is_reported_and_writes_nothing(qapp, tmp_path):
    window = build_window(make_config(tmp_path), mock=True, probe_encoders=False)

    def boom():
        raise RuntimeError("left camera failed to start grabbing")

    window._rig.start = boom
    try:
        setup = _start_session(window)
        assert setup.criticals and setup.criticals[-1][0] == "Session did not start"
        assert "left camera failed" in setup.criticals[-1][1]
        assert not setup.is_locked
        assert window.session_controller is None
        assert not (tmp_path / "amblyopia-ferret").exists()
    finally:
        window.close()


def test_close_releases_cameras_even_if_the_open_trial_fails(qapp, tmp_path):
    window = build_window(make_config(tmp_path), mock=True, probe_encoders=False)
    _start_session(window)
    controller = window.session_controller
    rig = controller.rig
    assert wait_until(lambda: all(c.controller.frames_received > 5 for c in rig.cameras))
    controller.toggle_trial()

    def boom():
        raise RuntimeError("writer failed")

    controller.toggle_trial = boom
    window.close()
    assert not rig.is_streaming
    assert not any(c.camera.is_streaming for c in rig.cameras)
