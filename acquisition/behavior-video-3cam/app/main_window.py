"""Top-level window: session setup -> recording -> review, plus the glue
that turns a locked session form into a running rig.

All the actual logic lives in the rig, the session controller and the
storage modules; this file only builds them in order and swaps screens.
"""

from __future__ import annotations

import logging
import subprocess
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtWidgets import QMainWindow, QPushButton, QStackedWidget, QVBoxLayout, QWidget

from app.config import AppConfig
from behavior_schema.session_metadata import CameraInfo
from capture.encoder import resolve_encoder
from capture.recording_session import RecordingSessionController
from capture.trial_state_machine import TrialPhase, TrialStateMachine
from gui.recording_screen import RecordingScreen
from gui.review_screen import ReviewScreen
from gui.session_setup_screen import SessionSetupResult, SessionSetupScreen
from paradigms.paradigm import Paradigm
from rig.camera_rig import CameraRig, PreflightResult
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


def resolve_codecs(config: AppConfig, probe: bool = True) -> dict[str, str]:
    """view -> codec that actually works here (probed once per distinct codec)."""
    cache: dict[str, str] = {}
    out: dict[str, str] = {}
    for cam in config.cameras:
        wanted = config.codec_for(cam)
        if wanted not in cache:
            cache[wanted] = resolve_encoder(wanted, config.encoder.fallback_codec) if probe else wanted
        out[cam.name] = cache[wanted]
    return out


class MainWindow(QMainWindow):
    def __init__(self, config: AppConfig, rig: CameraRig, paradigm: Paradigm, probe_encoders: bool = True) -> None:
        super().__init__()
        self.setWindowTitle(f"Acquisition: {config.rig_id} ({len(rig.cameras)} cameras)")
        self._config = config
        self._rig = rig
        self._paradigm = paradigm
        self._probe_encoders = probe_encoders
        self._last_preflight: PreflightResult | None = None
        self._session_log_handler: logging.Handler | None = None
        self.session_controller: RecordingSessionController | None = None

        root = Path(config.storage.session_root)
        ids = sorted({i for p in config.metadata.projects for i in known_animal_ids(root, p)})
        self.setup_screen = SessionSetupScreen(config.metadata, ids, self._run_preflight)
        self.setup_screen.session_started.connect(self._on_session_started)

        self.stack = QStackedWidget()
        self.stack.addWidget(self.setup_screen)
        self.setCentralWidget(self.stack)

    # -- setup -> recording --------------------------------------------------

    def _run_preflight(self) -> PreflightResult:
        self._last_preflight = self._rig.preflight(
            Path(self._config.storage.session_root),
            self._config.storage.min_free_gb,
            self._config.sync.require_trigger_verified,
        )
        for warning in self._last_preflight.warnings:
            logger.warning("preflight: %s", warning)
        return self._last_preflight

    def _on_session_started(self, result: SessionSetupResult) -> None:
        cfg = self._config
        # Start the rig before anything is written, so a camera that fails
        # here leaves no empty session folder behind.
        try:
            self._rig.start()
        except Exception as exc:  # noqa: BLE001 -- shown to the operator
            logger.exception("rig failed to start")
            self.setup_screen.start_failed(f"A camera failed to start: {exc}")
            return
        try:
            session_dir = create_session_directory(
                Path(cfg.storage.session_root), result.project_name, result.animal_id, result.date
            )
        except OSError as exc:
            self._rig.stop()
            self.setup_screen.start_failed(str(exc))
            return
        self._attach_session_log(session_dir)

        codecs = resolve_codecs(cfg, probe=self._probe_encoders)
        verified = self._last_preflight.user_set_verified if self._last_preflight else {}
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
            ffmpeg_encoder=";".join(f"{v}={c}" for v, c in codecs.items()),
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
            config=cfg,
            state_machine=state_machine,
            rig=self._rig,
            codecs=codecs,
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
        self._rig.stop()
        self.end_button.setEnabled(False)
        if (controller.session_dir / "trials.csv").exists():
            self.recording_screen.shutdown("Session ended.")
            self.review_screen = ReviewScreen(
                ReviewSessionController(controller.session_dir), self._paradigm.reason_codes
            )
            self.stack.addWidget(self.review_screen)
            self.stack.setCurrentWidget(self.review_screen)
        else:
            # Nothing to review; stay on this page but make it inert so no
            # trial can start on the stopped rig.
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
            self._rig.stop()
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
            root.setLevel(level)  # the session log gets [logging] level even if the console is quieter
        root.addHandler(handler)
        self._session_log_handler = handler

    def _detach_session_log(self) -> None:
        if self._session_log_handler is not None:
            logging.getLogger().removeHandler(self._session_log_handler)
            self._session_log_handler.close()
            self._session_log_handler = None
