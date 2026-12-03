"""Builds the CameraBackend for each [[cameras]] entry in config.toml.

The vendor backend is chosen per camera by its ``backend`` key, so a rig can
mix Basler and FLIR cameras. ``--mock`` replaces every camera with a
MockCamera. Vendor modules are imported only when selected, so neither
pypylon nor PySpin is needed unless that backend is in use.
"""

from __future__ import annotations

from app.config import CAMERA_BACKENDS, CameraConfig, CaptureConfig
from acquisition.camera_backend import CameraBackend


def create_camera(
    camera: CameraConfig, capture: CaptureConfig, *, mock: bool = False
) -> CameraBackend:
    if mock:
        from acquisition.mock_camera import MockCamera

        return MockCamera(
            serial=camera.serial, width=capture.width, height=capture.height, fps=capture.fps
        )
    if camera.backend == "basler":
        from acquisition.basler_camera import BaslerCamera

        return BaslerCamera(serial=camera.serial)
    if camera.backend == "spinnaker":
        from acquisition.spinnaker_camera import SpinnakerCamera

        return SpinnakerCamera(serial=camera.serial)
    raise ValueError(
        f"Unknown camera backend {camera.backend!r}; expected one of {CAMERA_BACKENDS}"
    )


def create_cameras(
    cameras: tuple[CameraConfig, ...], capture: CaptureConfig, *, mock: bool = False
) -> tuple[CameraBackend, ...]:
    return tuple(create_camera(c, capture, mock=mock) for c in cameras)
