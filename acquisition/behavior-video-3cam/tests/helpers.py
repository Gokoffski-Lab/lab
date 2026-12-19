"""Builders shared by the tests: a small AppConfig and a mock N-camera rig
that is hardware-triggered by one shared MockTriggerClock."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from app.camera_factory import mock_sync_info
from app.config import (
    AppConfig,
    CameraConfig,
    CaptureConfig,
    EncoderConfig,
    MetadataConfig,
    StagingConfig,
    StorageConfig,
    SyncConfig,
    TrialTimingConfig,
    validate_cameras,
)
from capture.mock_camera import MockCamera, MockTriggerClock
from capture.recording_session import RecordingSessionController
from capture.trial_state_machine import KeypressStopCondition, TrialStateMachine
from rig.camera_rig import CameraRig

FAST_TIMING = TrialTimingConfig(min_trial_duration_s=0.05, suspicious_duration_s=0.2, max_trial_duration_s=30.0)
VIEWS = ("top", "left", "right")


def make_config(
    tmp_path: Path | str = ".",
    views: tuple[str, ...] = VIEWS,
    roles: tuple[str, ...] | None = None,
    fps: int = 60,
    timing: TrialTimingConfig = FAST_TIMING,
    **overrides: Any,
) -> AppConfig:
    if roles is None:
        roles = ("master",) + ("slave",) * (len(views) - 1)
    cameras = tuple(
        CameraConfig(serial=f"SN{i:03d}", name=v, user_set="UserSet1", backend="basler", role=r)
        for i, (v, r) in enumerate(zip(views, roles))
    )
    validate_cameras(cameras)
    config = AppConfig(
        version="0.1.0",
        rig_id="test-rig",
        cameras=cameras,
        capture=CaptureConfig(fps=fps, width=16, height=16, queue_maxsize=400, preview_fps=15, preroll_buffer_s=0.1),
        encoder=EncoderConfig(codec="libx264", fallback_codec="libx264", crf=28, pixel_format="yuv420p"),
        sync=SyncConfig(tolerance_ms=1.0, window_s=1.0, lost_after_s=0.5, stop_wait_s=0.5, require_trigger_verified=True),
        active_paradigm="ferret",
        trial_timing=timing,
        keymap={"E": "experimenter_error", "O": "out_of_view", "V": "other_invalid"},
        reason_code_labels={
            "experimenter_error": "Handling/placement error",
            "out_of_view": "Animal left the field of view",
            "other_invalid": "Generic",
        },
        metadata=MetadataConfig(projects=("amblyopia-ferret",), experimenter_initials=("WL",), animal_id_regex="^[A-Za-z0-9]+$"),
        storage=StorageConfig(session_root=str(tmp_path), min_free_gb=0, modality="video", max_trials_per_session=99),
        staging=StagingConfig(target_path="", checksum_algorithm="sha256"),
        log_level="INFO",
    )
    return replace(config, **overrides) if overrides else config


def make_mock_rig(config: AppConfig, camera_kwargs: dict[str, dict[str, Any]] | None = None) -> tuple[CameraRig, MockTriggerClock]:
    """One MockCamera per configured view on a shared trigger clock. Each
    camera gets a different clock offset and drift, like real hardware.
    ``camera_kwargs[view]`` overrides MockCamera arguments for that view."""
    camera_kwargs = camera_kwargs or {}
    clock = MockTriggerClock(fps=config.capture.fps)
    external = all(c.role == "external" for c in config.cameras)
    backends = []
    for i, cam in enumerate(config.cameras):
        kwargs: dict[str, Any] = dict(
            trigger_clock=clock,
            drives_clock=cam.role == "master",
            sync_info=mock_sync_info(cam.role),
            clock_offset_ns=(i + 1) * 7_000_000_123,
            clock_ppm=(i - 1) * 50.0,
        )
        kwargs.update(camera_kwargs.get(cam.name, {}))
        backends.append(
            MockCamera(serial=cam.serial, width=config.capture.width, height=config.capture.height, fps=config.capture.fps, **kwargs)
        )
    if external:
        clock.start()
    return CameraRig.from_config(config, backends), clock


def make_session(tmp_path: Path, config: AppConfig | None = None, camera_kwargs=None, start: bool = True):
    config = config or make_config(tmp_path)
    rig, clock = make_mock_rig(config, camera_kwargs)
    if start:
        rig.start()
    state_machine = TrialStateMachine(config=config.trial_timing, stop_condition=KeypressStopCondition(), clock=time.monotonic)
    controller = RecordingSessionController(
        session_dir=tmp_path,
        animal_id="F000",
        project_name="amblyopia-ferret",
        date="20261213",
        initials="WL",
        config=config,
        state_machine=state_machine,
        rig=rig,
    )
    return controller, rig, clock


def teardown(rig: CameraRig, clock: MockTriggerClock) -> None:
    rig.stop()
    clock.stop()


def wait_until(predicate, timeout: float = 3.0, interval: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()
