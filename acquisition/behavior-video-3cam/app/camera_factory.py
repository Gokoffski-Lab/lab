"""Builds the CameraBackend for each [[cameras]] entry in config.toml.

The vendor backend is chosen per camera by its ``backend`` key, so a rig can
mix Basler and FLIR cameras. ``--mock`` replaces every camera with a
MockCamera; the mocks share one ``MockTriggerClock`` and report trigger
settings that match their configured role, so the whole 3-camera sync path
(preflight verification, trigger indexing, sync monitor) runs with no
hardware. Vendor modules are imported only when selected, so neither pypylon
nor PySpin is needed unless that backend is in use.
"""

from __future__ import annotations

from app.config import CAMERA_BACKENDS, CameraConfig, CaptureConfig
from capture.camera_backend import CameraBackend, SyncInfo


def mock_sync_info(role: str) -> SyncInfo:
    """What a correctly configured UserSet1 reports for each role."""
    if role == "master":
        return SyncInfo("Off", None, "FrameStart", "Line2", "ExposureActive")
    if role == "slave":
        return SyncInfo("On", "Line3", "FrameStart", "Line3", None)
    return SyncInfo("On", "Line1", "FrameStart", "Line1", None)  # external


def create_camera(
    camera: CameraConfig,
    capture: CaptureConfig,
    *,
    mock: bool = False,
    mock_clock: object | None = None,
) -> CameraBackend:
    if mock:
        from capture.mock_camera import MockCamera, MockTriggerClock

        clock = mock_clock if isinstance(mock_clock, MockTriggerClock) else None
        return MockCamera(
            serial=camera.serial,
            width=capture.width,
            height=capture.height,
            fps=capture.fps,
            trigger_clock=clock,
            drives_clock=camera.role == "master",
            sync_info=mock_sync_info(camera.role),
        )
    if camera.backend == "basler":
        from capture.basler_camera import BaslerCamera

        return BaslerCamera(serial=camera.serial)
    if camera.backend == "spinnaker":
        from capture.spinnaker_camera import SpinnakerCamera

        return SpinnakerCamera(serial=camera.serial)
    raise ValueError(
        f"Unknown camera backend {camera.backend!r}; expected one of {CAMERA_BACKENDS}"
    )


def create_cameras(
    cameras: tuple[CameraConfig, ...], capture: CaptureConfig, *, mock: bool = False
) -> tuple[CameraBackend, ...]:
    clock = None
    if mock:
        from capture.mock_camera import MockTriggerClock

        clock = MockTriggerClock(fps=capture.fps)
        if all(c.role == "external" for c in cameras):
            clock.start()  # an external TTL generator runs regardless of the cameras
    return tuple(create_camera(c, capture, mock=mock, mock_clock=clock) for c in cameras)
