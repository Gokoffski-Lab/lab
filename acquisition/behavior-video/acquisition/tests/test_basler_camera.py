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
os.environ.setdefault("PYLON_CAMEMU", "1")

from acquisition.basler_camera import BaslerCamera, ticks_to_ns  # noqa: E402
from acquisition.camera_backend import CameraBackend, CameraError  # noqa: E402
from acquisition.frame import Frame  # noqa: E402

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
