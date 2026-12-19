"""The rig: every camera of the session, started, checked and stopped as one.

Sits between the per-camera ``CaptureController``s and the
``RecordingSessionController``. Responsibilities:

- **Preflight for the whole rig.** Every camera is detected, loads and verifies
  its UserSet, and reports trigger settings that match its configured role;
  FFmpeg is present and the disk has room. Any failure fails the rig: a 3D
  session with one camera missing is not a session.
- **Start order.** Triggered cameras (slaves) start acquiring before the
  master, so the master's first pulse is every camera's first frame. External
  TTL rigs have no order. If any camera fails to start, every camera already
  started is stopped again: the rig never half-runs.
- **One trigger clock per start**, shared by every camera's indexer, and the
  ``SyncMonitor`` registered as a passive listener.
"""

from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence

from app.config import AppConfig, CameraConfig
from capture.camera_backend import CameraBackend, CameraError, SyncInfo
from capture.capture_controller import CaptureController
from rig.sync_monitor import SyncMonitor, SyncStatus
from rig.trigger_index import RigTriggerClock
from storage.disk import free_space_gb

logger = logging.getLogger(__name__)

# Lines a master may drive its trigger output from. All of these fire once per
# exposure on Basler ace / ace 2 cameras.
MASTER_LINE_SOURCES = ("ExposureActive", "FrameTriggerWait", "ExposureTriggerWait", "Timer1Active", "FlashWindow")


@dataclass(frozen=True)
class PreflightResult:
    passed: bool
    failures: tuple[str, ...]
    warnings: tuple[str, ...] = ()
    user_set_verified: dict[str, bool] = field(default_factory=dict)  # view -> verified
    sync_info: dict[str, SyncInfo | None] = field(default_factory=dict)


@dataclass
class RigCamera:
    """One configured camera and its live capture pipeline."""

    config: CameraConfig
    controller: CaptureController

    @property
    def view_name(self) -> str:
        return self.config.name

    @property
    def role(self) -> str:
        return self.config.role

    @property
    def camera(self) -> CameraBackend:
        return self.controller.camera


def check_trigger_role(role: str, info: SyncInfo | None) -> str | None:
    """Returns a failure message if ``info`` doesn't fit ``role``, else None."""
    if info is None or info.trigger_mode is None:
        return "trigger settings unreadable"
    if role == "master":
        if info.trigger_mode != "Off":
            return f"master must free-run (TriggerMode=Off), reads TriggerMode={info.trigger_mode}"
        if info.line_source is not None and info.line_source not in MASTER_LINE_SOURCES:
            return (
                f"master output line {info.line_selector} sources {info.line_source}; "
                f"expected one of {MASTER_LINE_SOURCES}"
            )
        return None
    # slave / external
    if info.trigger_mode != "On":
        return f"{role} camera must wait for a trigger (TriggerMode=On), reads TriggerMode={info.trigger_mode}"
    if info.trigger_selector not in (None, "FrameStart"):
        return f"{role} camera trigger selector is {info.trigger_selector}, expected FrameStart"
    if info.trigger_source in (None, "Software"):
        return f"{role} camera trigger source is {info.trigger_source}, expected a hardware line"
    return None


class CameraRig:
    def __init__(
        self,
        cameras: Sequence[RigCamera],
        monitor: SyncMonitor,
        fps: float,
        host_clock_ns: Callable[[], int] | None = None,
        frame_size: tuple[int, int] | None = None,
    ) -> None:
        if not cameras:
            raise ValueError("a rig needs at least one camera")
        self._cameras = tuple(cameras)
        self.monitor = monitor
        self._fps = fps
        self._host_clock_ns = host_clock_ns
        self._frame_size = frame_size  # (width, height) the writers expect
        self._streaming: list[RigCamera] = []
        for cam in self._cameras:
            cam.controller.add_listener(monitor.on_frame)

    @classmethod
    def from_config(cls, config: AppConfig, backends: Sequence[CameraBackend]) -> "CameraRig":
        if len(backends) != len(config.cameras):
            raise ValueError("one backend per [[cameras]] entry")
        cams = [
            RigCamera(
                config=cam_cfg,
                controller=CaptureController(
                    backend,
                    preroll_duration_s=config.capture.preroll_buffer_s,
                    fps=config.capture.fps,
                    view_name=cam_cfg.name,
                ),
            )
            for cam_cfg, backend in zip(config.cameras, backends)
        ]
        monitor = SyncMonitor(
            views=[c.name for c in config.cameras],
            fps=config.capture.fps,
            tolerance_ms=config.sync.tolerance_ms,
            window_s=config.sync.window_s,
            lost_after_s=config.sync.lost_after_s,
        )
        return cls(
            cams, monitor, fps=config.capture.fps, frame_size=(config.capture.width, config.capture.height)
        )

    # -- accessors -----------------------------------------------------------

    @property
    def cameras(self) -> tuple[RigCamera, ...]:
        return self._cameras

    @property
    def views(self) -> tuple[str, ...]:
        return tuple(c.view_name for c in self._cameras)

    @property
    def is_streaming(self) -> bool:
        return bool(self._streaming)

    def sync_status(self) -> SyncStatus:
        return self.monitor.status()

    def start_order(self) -> tuple[RigCamera, ...]:
        """Slaves first, master last; external rigs keep config order."""
        return tuple(sorted(self._cameras, key=lambda c: 1 if c.role == "master" else 0))

    # -- preflight -----------------------------------------------------------

    def preflight(
        self, session_root: Path, min_free_gb: float, require_trigger_verified: bool
    ) -> PreflightResult:
        failures: list[str] = []
        warnings: list[str] = []
        verified: dict[str, bool] = {}
        infos: dict[str, SyncInfo | None] = {}
        opened: list[RigCamera] = []

        for cam in self._cameras:
            label = f"{cam.view_name} ({cam.config.serial})"
            try:
                cam.camera.open()
            except CameraError as exc:
                failures.append(f"Camera {label} not detected: {exc}")
                verified[cam.view_name] = False
                continue
            opened.append(cam)

            ok = cam.camera.load_user_set(cam.config.user_set)
            verified[cam.view_name] = ok
            if not ok:
                failures.append(f"Camera {label}: {cam.config.user_set} failed to load or verify")
                continue

            info = cam.camera.sync_info()
            infos[cam.view_name] = info
            problem = check_trigger_role(cam.role, info)
            if problem is not None:
                message = f"Camera {label} ({cam.role}): {problem}"
                if info is None or info.trigger_mode is None:
                    (failures if require_trigger_verified else warnings).append(message)
                else:
                    failures.append(message)
            logger.info("preflight %s role=%s sync=%s", label, cam.role, info)

            size = cam.camera.frame_size()
            if self._frame_size is not None and size is not None and size != self._frame_size:
                failures.append(
                    f"Camera {label}: image is {size[0]}x{size[1]} but config.toml [capture] expects "
                    f"{self._frame_size[0]}x{self._frame_size[1]}. Fix Width/Height in {cam.config.user_set} "
                    "or the config"
                )

        if shutil.which("ffmpeg") is None:
            failures.append("FFmpeg not found on PATH")

        free_gb = free_space_gb(Path(session_root))
        if free_gb < min_free_gb:
            failures.append(f"Free disk space ({free_gb:.1f} GB) is below the {min_free_gb} GB threshold")

        passed = not failures
        if not passed:
            for cam in opened:  # session isn't starting; don't hold cameras open
                cam.camera.close()
        return PreflightResult(passed, tuple(failures), tuple(warnings), verified, infos)

    # -- streaming -----------------------------------------------------------

    def start(self) -> None:
        if self._streaming:
            return
        clock = (
            RigTriggerClock(round(1e9 / self._fps))
            if self._host_clock_ns is None
            else RigTriggerClock(round(1e9 / self._fps), self._host_clock_ns)
        )
        self.monitor.reset()
        try:
            for cam in self.start_order():
                cam.controller.start(clock)
                self._streaming.append(cam)
                logger.info("started %s (%s)", cam.view_name, cam.role)
        except Exception:
            logger.exception("rig start failed; stopping cameras already started")
            self.stop()
            raise

    def stop(self) -> None:
        """Stops in reverse start order (master first, so slaves see no
        partial last pulse) and closes every camera. Idempotent."""
        for cam in reversed(self._streaming):
            try:
                cam.controller.stop()
            except Exception:  # noqa: BLE001 -- keep stopping the rest
                logger.exception("error stopping %s", cam.view_name)
        self._streaming.clear()
        for cam in self._cameras:
            try:
                cam.camera.close()
            except Exception:  # noqa: BLE001
                logger.exception("error closing %s", cam.view_name)
