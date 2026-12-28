"""Top-level window: session setup -> recording -> review.

The glue that turns a locked session form into running cameras. All the
real logic lives in capture/, storage/ and the screens; this file only
builds them in order and swaps screens.
"""

from __future__ import annotations

import logging
import subprocess
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from PySide6.QtWidgets import QMainWindow, QPushButton, QStackedWidget, QVBoxLayout, QWidget

from app.config import AppConfig
from behavior_schema.session_metadata import CameraInfo
from capture.camera_backend import CameraBackend
from capture.capture_controller import CaptureController
from capture.encoder import resolve_encoder
from capture.preflight import PreflightResult, run_preflight_checks
from capture.recording_session import CameraRig, RecordingSessionController
from capture.trial_state_machine import TrialPhase, TrialStateMachine
from gui.recording_screen import RecordingScreen
from gui.review_screen import ReviewScreen
from gui.session_setup_screen import SessionSetupResult, SessionSetupScreen
from paradigms.paradigm import Paradigm
from storage.metadata import build_session_metadata
from storage.naming import create_session_directory, known_animal_ids
from storage.review import ReviewSessionController

logger = logging.getLogger(__name__)

_SUBPROJECT_DIR = Path(__file__).resolve().parent.parent


def git_commit() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], cwd=_SUBPROJECT_DIR, capture_output=True, text=True, timeout=5
        )
        return out.stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


class MainWindow(QMainWindow):
    def __init__(
        self,
        config: AppConfig,
        cameras: tuple[CameraBackend, ...],
        paradigm: Paradigm,
        probe_encoders: bool = True,
    ) -> None:
        super().__init__()
        if len(cameras) != len(config.cameras):
            raise ValueError("one camera backend per [[cameras]] entry")
        self.setWindowTitle(f"Acquisition: {config.rig_id}")
        self._config = config
        self._cameras = cameras
        self._paradigm = paradigm
        self._probe_encoders = probe_encoders
        self._last_preflight: PreflightResult | None = None
        self._streaming: list[CaptureController] = []
        self._session_log_handler: logging.Handler | None = None
        self.session_controller: RecordingSessionController | None = None
        self.rigs = [
            CameraRig(
                view_name=cam_cfg.name,
                controller=CaptureController(
                    backend, preroll_duration_s=config.capture.preroll_buffer_s, fps=config.capture.fps
                ),
            )
            for cam_cfg, backend in zip(config.cameras, cameras)
        ]

        root = Path(config.storage.session_root)
        self.setup_screen = SessionSetupScreen(config.metadata, known_animal_ids(root), self._run_preflight)
        self.setup_screen.session_started.connect(self._on_session_started)

        self.stack = QStackedWidget()
        self.stack.addWidget(self.setup_screen)
        self.setCentralWidget(self.stack)

    @property
    def is_streaming(self) -> bool:
        return bool(self._streaming)

    # -- setup -> recording --------------------------------------------------

    def _run_preflight(self) -> PreflightResult:
        """Every camera must pass; one failure blocks the session."""
        failures: list[str] = []
        verified: dict[str, bool] = {}
        for cam_cfg, backend in zip(self._config.cameras, self._cameras):
            result = run_preflight_checks(
                backend,
                cam_cfg.user_set,
                Path(self._config.storage.session_root),
                self._config.storage.min_free_gb,
            )
            verified[cam_cfg.name] = result.passed
            for failure in result.failures:
                text = f"{cam_cfg.name} ({cam_cfg.serial}): {failure}"
                if text not in failures:
                    failures.append(text)
        if failures:
            for backend in self._cameras:  # session isn't starting; release them all
                backend.close()
        self._verified = verified
        self._last_preflight = PreflightResult(passed=not failures, failures=tuple(failures))
        return self._last_preflight

    def _start_cameras(self) -> None:
        """All or nothing: if one camera fails, the ones started are stopped."""
        try:
            for rig in self.rigs:
                rig.controller.start()
                self._streaming.append(rig.controller)
        except Exception:
            self._stop_cameras()
            raise

    def _stop_cameras(self) -> None:
        for controller in reversed(self._streaming):
            try:
                controller.stop()
            except Exception:  # noqa: BLE001 -- keep stopping the rest
                logger.exception("error stopping a camera")
        self._streaming.clear()

    def _on_session_started(self, result: SessionSetupResult) -> None:
        cfg = self._config
        # Cameras first, so a camera that fails to start leaves no empty
        # session folder behind.
        try:
            self._start_cameras()
        except Exception as exc:  # noqa: BLE001 -- shown to the operator
            logger.exception("cameras failed to start")
            self.setup_screen.start_failed(f"A camera failed to start: {exc}")
            return
        try:
            session_dir = create_session_directory(
                Path(cfg.storage.session_root),
                result.animal_id,
                result.project_name,
                result.date,
                result.experimenter_initials,
            )
        except OSError as exc:
            self._stop_cameras()
            self.setup_screen.start_failed(str(exc))
            return
        self._attach_session_log(session_dir)

        codec = (
            resolve_encoder(cfg.encoder.codec, cfg.encoder.fallback_codec) if self._probe_encoders else cfg.encoder.codec
        )
        session_cfg = replace(cfg, encoder=replace(cfg.encoder, codec=codec))
        verified = getattr(self, "_verified", {})
        meta = build_session_metadata(
            animal_id=result.animal_id,
            project_name=result.project_name,
            date=result.date,
            experimenter_initials=result.experimenter_initials,
            session_start_timestamp=datetime.now(),
            cameras=tuple(
                CameraInfo(serial=c.serial, user_set_loaded=c.user_set, user_set_verified=verified.get(c.name, False))
                for c in cfg.cameras
            ),
            app_version=cfg.version,
            git_commit=git_commit(),
            ffmpeg_encoder=codec,
            ffmpeg_params=f"crf/global_quality={cfg.encoder.crf} pix_fmt={cfg.encoder.pixel_format}",
            rig_id=cfg.rig_id,
        )
        meta.write_json(session_dir / "session_metadata.json")

        state_machine = TrialStateMachine(
            config=cfg.trial_timing, stop_condition=self._paradigm.default_stop_condition(), clock=time.monotonic
        )
        self.session_controller = RecordingSessionController(
            session_dir=session_dir,
            animal_id=result.animal_id,
            project_name=result.project_name,
            date=result.date,
            initials=result.experimenter_initials,
            config=session_cfg,
            state_machine=state_machine,
            rigs=self.rigs,
        )

        self.recording_screen = RecordingScreen(
            self.session_controller, self._paradigm.reason_codes, cfg.capture.preview_fps
        )
        self.end_button = QPushButton("End Session")
        self.end_button.clicked.connect(self.end_session)
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(self.recording_screen)
        layout.addWidget(self.end_button)
        self.stack.addWidget(page)
        self.stack.setCurrentWidget(page)
        self.recording_screen.setFocus()

    # -- recording -> review -------------------------------------------------

    def end_session(self) -> None:
        controller = self.session_controller
        if controller is None:
            return
        if controller.phase is TrialPhase.RECORDING:
            self.recording_screen.message_label.setText("Stop the current trial before ending the session.")
            return
        self._stop_cameras()
        self.end_button.setEnabled(False)
        session_dir = controller.session_dir
        if (session_dir / "trials.csv").exists():
            self.recording_screen.shutdown("Session ended.")
            self.review_screen = ReviewScreen(ReviewSessionController(session_dir), self._paradigm.reason_codes)
            self.stack.addWidget(self.review_screen)
            self.stack.setCurrentWidget(self.review_screen)
        else:
            self.recording_screen.shutdown("Session ended with no trials. Close the window.")
        self._detach_session_log()

    def closeEvent(self, event) -> None:  # noqa: N802 -- Qt override
        controller = self.session_controller
        try:
            if controller is not None and controller.phase is TrialPhase.RECORDING:
                controller.toggle_trial()  # finalize the open trial rather than lose it
        except Exception:  # noqa: BLE001 -- still release the cameras below
            logger.exception("could not finalize the open trial on close")
        finally:
            self._stop_cameras()
            for backend in self._cameras:
                try:
                    backend.close()
                except Exception:  # noqa: BLE001
                    logger.exception("error closing a camera")
            self._detach_session_log()
            super().closeEvent(event)

    # -- per-session log file (CLAUDE.md "Conventions") ----------------------

    def _attach_session_log(self, session_dir: Path) -> None:
        handler = logging.FileHandler(session_dir / "acquisition.log", encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        level = getattr(logging, self._config.log_level.upper(), logging.INFO)
        handler.setLevel(level)
        root = logging.getLogger()
        if root.level > level:
            root.setLevel(level)
        root.addHandler(handler)
        self._session_log_handler = handler

    def _detach_session_log(self) -> None:
        if self._session_log_handler is not None:
            logging.getLogger().removeHandler(self._session_log_handler)
            self._session_log_handler.close()
            self._session_log_handler = None
