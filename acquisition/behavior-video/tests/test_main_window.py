"""End-to-end with mock cameras: `python -m app --mock` minus the event loop.
Setup form -> preflight -> session lock -> trial -> end session -> review."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path

from app.__main__ import build_window, parse_args
from app.config import TrialTimingConfig, load_config
from behavior_schema.session_metadata import SessionMetadata
from behavior_schema.trials import read_trials_csv

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.toml"


def _config(tmp_path, **storage):
    config = load_config(CONFIG_PATH)
    return replace(
        config,
        capture=replace(config.capture, width=16, height=16, preroll_buffer_s=0.2),
        encoder=replace(config.encoder, codec="libx264"),
        trial_timing=TrialTimingConfig(min_trial_duration_s=0.05, suspicious_duration_s=0.2, max_trial_duration_s=30),
        storage=replace(config.storage, session_root=str(tmp_path), min_free_gb=storage.get("min_free_gb", 0)),
    )


def _wait_until(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def _start_session(window, animal_id="R000"):
    setup = window.setup_screen
    setup.criticals = []
    setup._show_warning = lambda title, text: setup.criticals.append((title, text))
    setup._show_critical = lambda title, text: setup.criticals.append((title, text))
    setup.animal_id_edit.setText(animal_id)
    setup.start_button.click()
    return setup


def test_mock_app_runs_a_full_session(qapp, tmp_path):
    config = _config(tmp_path)
    window = build_window(config, mock=True, probe_encoders=False)
    try:
        setup = _start_session(window)
        assert setup.criticals == []
        assert setup.is_locked
        controller = window.session_controller
        session_dir = controller.session_dir
        assert session_dir == tmp_path / "pdct-pilot" / f"sub-R000_ses-{setup.date_label.text()}"

        meta = SessionMetadata.read_json(session_dir / "session_metadata.json")
        assert [c.serial for c in meta.cameras] == [c.serial for c in config.cameras]
        assert all(c.user_set_verified for c in meta.cameras)

        assert _wait_until(lambda: all(r.controller.latest_frame is not None for r in window.rigs))
        controller.toggle_trial()
        time.sleep(0.5)
        controller.toggle_trial()
        assert len(list(session_dir.glob("*.mp4"))) == len(config.cameras)
        _, (record,) = read_trials_csv(session_dir / "trials.csv")
        # Pre-roll frames are not counted in the rate (~120 fps if they were).
        assert 0 < record.achieved_fps < 1.5 * config.capture.fps, record.achieved_fps

        window.end_session()
        assert not window.is_streaming
        assert window.stack.currentWidget() is window.review_screen
        assert window.review_screen.table.rowCount() == 1
        assert (session_dir / "acquisition.log").read_text(encoding="utf-8")
    finally:
        window.close()


def test_preflight_failure_blocks_session(qapp, tmp_path):
    window = build_window(_config(tmp_path, min_free_gb=1e9), mock=True, probe_encoders=False)
    try:
        setup = _start_session(window)
        assert setup.criticals and setup.criticals[0][0] == "Preflight failed"
        assert window.session_controller is None
        assert not setup.is_locked
        assert not any(tmp_path.iterdir())
    finally:
        window.close()


def test_camera_start_failure_is_reported_and_writes_nothing(qapp, tmp_path):
    window = build_window(_config(tmp_path), mock=True, probe_encoders=False)

    def boom(_on_frame):
        raise RuntimeError("camera failed to start grabbing")

    window.rigs[-1].controller._camera.start_streaming = boom
    try:
        setup = _start_session(window)
        assert setup.criticals and setup.criticals[-1][0] == "Session did not start"
        assert "failed to start grabbing" in setup.criticals[-1][1]
        assert not setup.is_locked
        assert not window.is_streaming
        assert window.session_controller is None
        assert not any(tmp_path.iterdir())
    finally:
        window.close()


def test_end_session_without_trials_leaves_no_way_to_record(qapp, tmp_path):
    window = build_window(_config(tmp_path), mock=True, probe_encoders=False)
    try:
        _start_session(window)
        screen = window.recording_screen
        window.end_session()
        assert not window.is_streaming
        assert not screen.isEnabled()
        assert not screen._timer.isActive()
        assert not window.end_button.isEnabled()
        assert "no trials" in screen.message_label.text()
    finally:
        window.close()


def test_close_releases_cameras_even_if_the_open_trial_fails(qapp, tmp_path):
    window = build_window(_config(tmp_path), mock=True, probe_encoders=False)
    _start_session(window)
    controller = window.session_controller
    assert _wait_until(lambda: all(r.controller.latest_frame is not None for r in window.rigs))
    controller.toggle_trial()

    def boom():
        raise RuntimeError("writer failed")

    controller.toggle_trial = boom
    window.close()
    assert not window.is_streaming
    assert not any(r.controller._camera.is_streaming for r in window.rigs)


def test_trial_errors_are_shown_on_screen(qapp, tmp_path):
    window = build_window(_config(tmp_path), mock=True, probe_encoders=False)
    try:
        _start_session(window)
        controller = window.session_controller
        screen = window.recording_screen

        def boom():
            raise RuntimeError("ffmpeg exited 1")

        controller.toggle_trial = boom
        screen._toggle_trial()
        assert "RECORDING ERROR" in screen.message_label.text()
        controller.tick = boom
        screen._on_timer()
        assert "ffmpeg exited 1" in screen.message_label.text()
    finally:
        window.close()


def test_shipped_config_builds_in_mock_mode(qapp):
    window = build_window(load_config(CONFIG_PATH), mock=True, probe_encoders=False)
    window.close()


def test_cli_flags():
    args = parse_args(["--mock"])
    assert args.mock is True
