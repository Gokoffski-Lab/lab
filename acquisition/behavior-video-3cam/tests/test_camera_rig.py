"""CameraRig: whole-rig preflight, start order, rollback, live sync on mock
cameras, and the trigger-role checks against SyncInfo."""

from __future__ import annotations

import pytest

from capture.camera_backend import SyncInfo
from rig.camera_rig import check_trigger_role
from rig.sync_monitor import SyncState

from helpers import make_config, make_mock_rig, teardown, wait_until


def test_preflight_passes_on_a_correctly_wired_mock_rig(tmp_path):
    rig, clock = make_mock_rig(make_config(tmp_path))
    try:
        result = rig.preflight(tmp_path, min_free_gb=0, require_trigger_verified=True)
        assert result.passed, result.failures
        assert result.user_set_verified == {"top": True, "left": True, "right": True}
        assert result.sync_info["top"].trigger_mode == "Off"
    finally:
        teardown(rig, clock)


def test_preflight_fails_whole_rig_if_one_camera_is_missing(tmp_path):
    rig, clock = make_mock_rig(make_config(tmp_path), {"left": {"fail_open": True}})
    try:
        result = rig.preflight(tmp_path, min_free_gb=0, require_trigger_verified=True)
        assert not result.passed
        assert any("left" in f and "not detected" in f for f in result.failures)
        assert not any(c.camera.is_open for c in rig.cameras)  # released on failure
    finally:
        teardown(rig, clock)


def test_preflight_fails_on_user_set_failure(tmp_path):
    rig, clock = make_mock_rig(make_config(tmp_path), {"right": {"user_set_ok": False}})
    try:
        result = rig.preflight(tmp_path, min_free_gb=0, require_trigger_verified=True)
        assert not result.passed
        assert result.user_set_verified["right"] is False
    finally:
        teardown(rig, clock)


def test_preflight_fails_when_a_slave_is_free_running(tmp_path):
    rig, clock = make_mock_rig(
        make_config(tmp_path), {"left": {"sync_info": SyncInfo("Off", None, "FrameStart", None, None)}}
    )
    try:
        result = rig.preflight(tmp_path, min_free_gb=0, require_trigger_verified=True)
        assert not result.passed
        assert any("left" in f and "TriggerMode=On" in f for f in result.failures)
    finally:
        teardown(rig, clock)


def test_unreadable_trigger_settings_fail_or_warn_by_config(tmp_path):
    rig, clock = make_mock_rig(make_config(tmp_path), {"right": {"sync_info": None}})
    try:
        strict = rig.preflight(tmp_path, min_free_gb=0, require_trigger_verified=True)
        assert not strict.passed
        lenient = rig.preflight(tmp_path, min_free_gb=0, require_trigger_verified=False)
        assert lenient.passed
        assert any("right" in w for w in lenient.warnings)
    finally:
        teardown(rig, clock)


def test_preflight_blocks_below_disk_threshold(tmp_path):
    rig, clock = make_mock_rig(make_config(tmp_path))
    try:
        result = rig.preflight(tmp_path, min_free_gb=1e9, require_trigger_verified=True)
        assert not result.passed
        assert any("disk space" in f.lower() for f in result.failures)
    finally:
        teardown(rig, clock)


def test_slaves_start_before_master_and_master_stops_first(tmp_path):
    rig, clock = make_mock_rig(make_config(tmp_path))
    try:
        assert [c.view_name for c in rig.start_order()] == ["left", "right", "top"]
        rig.start()
        stamps = {c.view_name: c.camera.start_order_stamp for c in rig.cameras}
        assert stamps["top"] > stamps["left"] and stamps["top"] > stamps["right"]
    finally:
        teardown(rig, clock)


def test_master_slave_rig_starts_every_camera_on_trigger_zero(tmp_path):
    rig, clock = make_mock_rig(make_config(tmp_path))
    try:
        firsts: dict[str, int] = {}
        for cam in rig.cameras:
            cam.controller.add_listener(lambda v, f: firsts.setdefault(v, f.trigger_index))
        rig.start()
        assert wait_until(lambda: len(firsts) == 3)
        assert firsts == {"top": 0, "left": 0, "right": 0}
    finally:
        teardown(rig, clock)


def test_live_sync_is_ok_then_degraded_when_a_camera_misses_pulses(tmp_path):
    rig, clock = make_mock_rig(make_config(tmp_path), {"right": {"drop_triggers": set(range(40, 1000, 7))}})
    try:
        rig.start()
        assert wait_until(lambda: rig.sync_status().state is SyncState.OK, timeout=0.6)
        assert wait_until(lambda: rig.sync_status().state is SyncState.DEGRADED, timeout=3.0)
        assert "right" in rig.sync_status().reason
    finally:
        teardown(rig, clock)


def test_external_trigger_rig_syncs(tmp_path):
    config = make_config(tmp_path, roles=("external", "external", "external"))
    rig, clock = make_mock_rig(config)
    try:
        assert rig.preflight(tmp_path, 0, True).passed
        rig.start()
        assert wait_until(lambda: all(c.controller.frames_received > 30 for c in rig.cameras))
        status = rig.sync_status()
        assert status.state is SyncState.OK, status.reason
    finally:
        teardown(rig, clock)


def test_failed_start_rolls_back_cameras_already_started(tmp_path):
    rig, clock = make_mock_rig(make_config(tmp_path))
    master = next(c for c in rig.cameras if c.role == "master")

    def boom(_on_frame):
        raise RuntimeError("master failed to start")

    master.camera.start_streaming = boom
    try:
        with pytest.raises(RuntimeError):
            rig.start()
        assert not rig.is_streaming
        assert not any(c.camera.is_streaming for c in rig.cameras)
    finally:
        teardown(rig, clock)


def test_stop_is_idempotent(tmp_path):
    rig, clock = make_mock_rig(make_config(tmp_path))
    rig.start()
    rig.stop()
    rig.stop()
    clock.stop()
    assert not rig.is_streaming


@pytest.mark.parametrize(
    "role, info, ok",
    [
        ("master", SyncInfo("Off", None, "FrameStart", "Line2", "ExposureActive"), True),
        ("master", SyncInfo("On", "Line1", "FrameStart", None, None), False),
        ("master", SyncInfo("Off", None, "FrameStart", "Line2", "UserOutput1"), False),
        ("slave", SyncInfo("On", "Line3", "FrameStart", "Line3", None), True),
        ("slave", SyncInfo("On", "Software", "FrameStart", None, None), False),
        ("slave", SyncInfo("On", "Line3", "AcquisitionStart", None, None), False),
        ("external", SyncInfo("Off", None, None, None, None), False),
        ("external", None, False),
    ],
)
def test_check_trigger_role(role, info, ok):
    assert (check_trigger_role(role, info) is None) is ok


def test_rig_restart_streams_again(tmp_path):
    rig, clock = make_mock_rig(make_config(tmp_path))
    try:
        rig.start()
        assert wait_until(lambda: all(c.controller.frames_received > 5 for c in rig.cameras))
        rig.stop()
        before = {c.view_name: c.controller.frames_received for c in rig.cameras}
        rig.start()
        assert wait_until(lambda: all(c.controller.frames_received > before[c.view_name] + 5 for c in rig.cameras))
        assert wait_until(lambda: rig.sync_status().state is SyncState.OK)
    finally:
        teardown(rig, clock)


def test_preflight_fails_when_a_camera_image_size_differs_from_config(tmp_path):
    rig, clock = make_mock_rig(make_config(tmp_path))
    left = next(c for c in rig.cameras if c.view_name == "left")
    left.camera._height = 24  # e.g. UserSet1 saved with a different ROI
    try:
        result = rig.preflight(tmp_path, min_free_gb=0, require_trigger_verified=True)
        assert not result.passed
        assert any("left" in f and "16x24" in f for f in result.failures), result.failures
    finally:
        teardown(rig, clock)
