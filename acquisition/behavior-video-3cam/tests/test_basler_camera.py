"""BaslerCamera against the pylon camera emulator -- no hardware attached.

pypylon ships a software camera ("Emulation", serial 0815-0000) enabled by
PYLON_CAMEMU. It exposes only the "Default" UserSet and stamps timestamp 0,
so these tests check the lifecycle, event-driven streaming, Mono8 frames
and increasing frame IDs -- not real UserSet1 contents or real timestamps
(see BASLER_PLAN.md "Hardware validation checklist").
"""

from __future__ import annotations

import os
import threading
import time

import pytest

# Must be set before pylon's transport layer factory first initializes.
os.environ.setdefault("PYLON_CAMEMU", "3")  # conftest normally sets this first

from capture.basler_camera import BaslerCamera, ticks_to_ns  # noqa: E402
from capture.camera_backend import CameraBackend, CameraError  # noqa: E402
from capture.frame import Frame  # noqa: E402

EMULATOR_SERIAL = "0815-0000"


def _pylon_available() -> bool:
    try:
        import pypylon  # noqa: F401
    except ImportError:
        return False
    return True


needs_pylon = pytest.mark.skipif(not _pylon_available(), reason="pypylon not installed")


def test_basler_camera_satisfies_camera_backend():
    camera = BaslerCamera(serial="12345678")
    assert isinstance(camera, CameraBackend)
    assert camera.serial == "12345678"
    assert camera.is_streaming is False


def test_close_and_stop_are_safe_before_open():
    camera = BaslerCamera(serial="12345678")
    camera.stop_streaming()
    camera.close()
    assert camera.load_user_set("UserSet1") is False


def test_open_without_pypylon_raises_camera_error(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "pypylon" or name.startswith("pypylon."):
            raise ImportError("no pypylon")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(CameraError, match="pypylon"):
        BaslerCamera(serial="12345678").open()


@pytest.mark.parametrize(
    ("ticks", "freq", "expected"),
    [
        (123_456_789, 1_000_000_000, 123_456_789),  # USB3 / ace 2: already ns
        (125_000_000, 125_000_000, 1_000_000_000),  # GigE ace classic: 125 MHz
        (1, 125_000_000, 8),
    ],
)
def test_ticks_to_ns(ticks, freq, expected):
    assert ticks_to_ns(ticks, freq) == expected


@needs_pylon
def test_open_unknown_serial_raises_camera_error():
    with pytest.raises(CameraError):
        BaslerCamera(serial="does-not-exist").open()


@needs_pylon
def test_emulator_user_set_load_and_verify():
    camera = BaslerCamera(serial=EMULATOR_SERIAL)
    camera.open()
    try:
        assert camera.load_user_set("Default") is True
        # The emulator has no UserSet1: a failed load must return False, not raise.
        assert camera.load_user_set("UserSet1") is False
    finally:
        camera.close()
    camera.close()  # idempotent


@needs_pylon
def test_emulator_streams_mono8_frames_event_driven():
    camera = BaslerCamera(serial=EMULATOR_SERIAL)
    frames: list[Frame] = []
    threads: set[str] = set()
    lock = threading.Lock()

    def on_frame(frame: Frame) -> None:
        with lock:
            frames.append(frame)
            threads.add(threading.current_thread().name)

    camera.open()
    try:
        assert camera.load_user_set("Default")
        camera.start_streaming(on_frame)
        assert camera.is_streaming
        camera.start_streaming(on_frame)  # idempotent while streaming
        deadline = time.monotonic() + 5.0
        while len(frames) < 10 and time.monotonic() < deadline:
            time.sleep(0.05)
        camera.stop_streaming()
        assert not camera.is_streaming
        camera.stop_streaming()  # idempotent
    finally:
        camera.close()

    assert len(frames) >= 10
    first = frames[0]
    assert first.image.ndim == 2 and first.image.dtype.name == "uint8"
    ids = [f.frame_id for f in frames]
    assert ids == sorted(ids) and len(set(ids)) == len(ids)
    # Frames arrive on pylon's grab thread, not the caller's (invariant 3).
    assert threading.main_thread().name not in threads


# -- three emulated cameras together (the ferret rig shape) -------------------

EMULATOR_SERIALS = ("0815-0000", "0815-0001", "0815-0002")


@needs_pylon
def test_three_emulated_basler_cameras_stream_together():
    cameras = [BaslerCamera(serial=s) for s in EMULATOR_SERIALS]
    frames: dict[str, list[Frame]] = {s: [] for s in EMULATOR_SERIALS}
    lock = threading.Lock()

    def collector(serial):
        def on_frame(frame):
            with lock:
                frames[serial].append(frame)
        return on_frame

    try:
        for cam in cameras:
            cam.open()
            assert cam.load_user_set("Default")
        for cam in cameras:
            cam.start_streaming(collector(cam.serial))
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and min(len(v) for v in frames.values()) < 20:
            time.sleep(0.05)
    finally:
        for cam in cameras:
            cam.close()

    for serial, got in frames.items():
        assert len(got) >= 20, serial
        ids = [f.frame_id for f in got]
        assert ids == sorted(ids), serial
        assert got[0].image.ndim == 2


@needs_pylon
def test_sync_info_reads_trigger_nodes_without_writing():
    cam = BaslerCamera(serial=EMULATOR_SERIALS[1])
    try:
        cam.open()
        assert cam.load_user_set("Default")
        info = cam.sync_info()
        assert info is not None
        assert info.trigger_mode in ("On", "Off")
        assert info.trigger_selector is not None
        # Reading twice gives the same answer: nothing was changed.
        assert cam.sync_info() == info
    finally:
        cam.close()
    assert cam.sync_info() is None  # closed


@needs_pylon
def test_rig_preflight_flags_an_unwired_emulator_rig(tmp_path):
    """The emulator free-runs with no output line, so a master/slave rig
    built on it must fail preflight with a trigger-wiring message per camera."""
    from dataclasses import replace

    from rig.camera_rig import CameraRig
    from helpers import make_config

    config = make_config(tmp_path)
    config = replace(
        config,
        cameras=tuple(
            replace(c, serial=s, user_set="Default") for c, s in zip(config.cameras, EMULATOR_SERIALS)
        ),
    )
    rig = CameraRig.from_config(config, [BaslerCamera(serial=s) for s in EMULATOR_SERIALS])
    try:
        result = rig.preflight(tmp_path, min_free_gb=0, require_trigger_verified=True)
    finally:
        rig.stop()
    assert not result.passed
    assert all(result.user_set_verified.values())
    for view in ("top", "left", "right"):
        assert any(f.startswith(f"Camera {view} ") for f in result.failures), result.failures
