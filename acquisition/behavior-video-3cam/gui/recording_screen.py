"""Recording screen (screen 2 of 3): one preview per camera, large-font
readouts (including per-camera drops and rig sync status), spacebar control,
reason-code hotkeys, flag targeting, visual flag feedback.

Large font for trial counter/state/elapsed/flags/dropped-frame count is the
one deliberate exception to "stock Qt widgets, standard layouts"
(CLAUDE.md "GUI style"). All control logic lives in
RecordingSessionController + TrialStateMachine; this widget only renders
their state and forwards Qt events to them -- never welds trial-stop policy
into a keypress handler (invariant 8).
"""

from __future__ import annotations

import logging

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage, QKeyEvent, QPixmap
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from capture.frame import Frame
from capture.recording_session import RecordingSessionController
from capture.trial_state_machine import TrialPhase, TrialToggleAction
from paradigms.paradigm import ReasonCode

logger = logging.getLogger(__name__)

_LARGE_FONT = "font-size: 24pt; font-weight: bold;"
_ERROR_STYLE = "color: #c00; font-size: 16pt; font-weight: bold;"
_CHIP_INACTIVE = "padding: 4px 10px; border: 1px solid gray; border-radius: 4px;"
_PREVIEW_MIN_W, _PREVIEW_MIN_H = 320, 180  # layout minimum only; frames are scaled to fit
_CHIP_ACTIVE = "padding: 4px 10px; border: 2px solid #c00; border-radius: 4px; background-color: #fdd; font-weight: bold;"


def frame_to_pixmap(frame: Frame) -> QPixmap:
    height, width = frame.image.shape
    image = QImage(frame.image.tobytes(), width, height, width, QImage.Format.Format_Grayscale8)
    return QPixmap.fromImage(image)


class RecordingScreen(QWidget):
    def __init__(
        self,
        controller: RecordingSessionController,
        reason_codes: tuple[ReasonCode, ...],
        preview_fps: int,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._controller = controller
        self._key_to_code = {rc.key.upper(): rc.code for rc in reason_codes}

        self.state_label = QLabel()
        self.state_label.setStyleSheet(_LARGE_FONT)
        self.trial_counter_label = QLabel()
        self.trial_counter_label.setStyleSheet(_LARGE_FONT)
        self.elapsed_label = QLabel()
        self.elapsed_label.setStyleSheet(_LARGE_FONT)
        self.dropped_frames_label = QLabel()
        self.dropped_frames_label.setStyleSheet(_LARGE_FONT)
        self.sync_label = QLabel()
        self.sync_label.setStyleSheet(_LARGE_FONT)
        self.message_label = QLabel()

        readout_layout = QHBoxLayout()
        for label in (self.state_label, self.trial_counter_label, self.elapsed_label, self.dropped_frames_label):
            readout_layout.addWidget(label)

        self.flag_chips: dict[str, QLabel] = {}
        flags_layout = QHBoxLayout()
        for rc in reason_codes:
            chip = QLabel(f"[{rc.key}] {rc.label}")
            chip.setStyleSheet(_CHIP_INACTIVE)
            self.flag_chips[rc.code] = chip
            flags_layout.addWidget(chip)

        self.start_stop_button = QPushButton("Start / Stop (Space)")
        self.start_stop_button.clicked.connect(self._toggle_trial)
        self.discard_button = QPushButton("Discard Last (Ctrl+Delete)")
        self.discard_button.clicked.connect(self._discard_last)
        buttons_layout = QHBoxLayout()
        buttons_layout.addWidget(self.start_stop_button)
        buttons_layout.addWidget(self.discard_button)

        # One column per camera: view name, preview, per-camera drop count.
        self.preview_labels: list[QLabel] = []
        self.camera_drop_labels: dict[str, QLabel] = {}
        preview_layout = QGridLayout()
        for i, cam in enumerate(controller.rig.cameras):
            preview_layout.addWidget(QLabel(f"{cam.view_name} ({cam.role})"), 0, i)
            label = QLabel(cam.view_name)
            label.setMinimumSize(_PREVIEW_MIN_W, _PREVIEW_MIN_H)
            preview_layout.addWidget(label, 1, i)
            self.preview_labels.append(label)
            drops = QLabel()
            drops.setStyleSheet(_LARGE_FONT)
            preview_layout.addWidget(drops, 2, i)
            self.camera_drop_labels[cam.view_name] = drops

        layout = QVBoxLayout()
        layout.addLayout(readout_layout)
        layout.addWidget(self.sync_label)
        layout.addWidget(self.message_label)
        layout.addLayout(flags_layout)
        layout.addLayout(buttons_layout)
        layout.addLayout(preview_layout)
        self.setLayout(layout)

        self._refresh()

        self._error_text = ""
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._on_timer)
        self._timer.start(max(1, int(1000 / preview_fps)))

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 -- Qt override
        if event.key() == Qt.Key.Key_Space:
            self._toggle_trial()
            return
        if event.key() == Qt.Key.Key_Delete and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self._discard_last()
            return
        code = self._key_to_code.get(event.text().upper())
        if code is not None:
            self._controller.toggle_flag(code)
            self._refresh()
            return
        super().keyPressEvent(event)

    def shutdown(self, message: str) -> None:
        """Called once the rig has stopped: no more trials, keys or ticks."""
        self._timer.stop()
        self.start_stop_button.setEnabled(False)
        self.setEnabled(False)
        self.message_label.setText(message)

    def _show_error(self, exc: Exception) -> None:
        logger.error("trial error: %s", exc)
        self.message_label.setStyleSheet(_ERROR_STYLE)
        # Sticky for the rest of the session: later keypresses don't clear it.
        self._error_text = f"RECORDING ERROR, check this trial's videos: {exc}"
        self.message_label.setText(self._error_text)

    def _toggle_trial(self) -> None:
        try:
            action = self._controller.toggle_trial()
        except Exception as exc:  # noqa: BLE001 -- show it; never swallow silently
            self._show_error(exc)
            self._refresh()
            return
        if action is TrialToggleAction.REFUSED_MAX_TRIALS:
            self.message_label.setText("Trial limit for this session reached; start a new session.")
        elif action is TrialToggleAction.SWALLOWED_MIN_DURATION:
            self.message_label.setText("Too soon to stop: minimum trial duration not reached.")
        else:
            self.message_label.setText(self._error_text)
        self._refresh()

    def _discard_last(self) -> None:
        self._controller.discard_last()
        self._refresh()

    def _on_timer(self) -> None:
        try:
            self._controller.tick()
        except Exception as exc:  # noqa: BLE001 -- auto-stop failed to finalize
            self._show_error(exc)
        self._refresh()
        self._refresh_preview()

    def _refresh(self) -> None:
        phase = self._controller.phase
        self.state_label.setText("RECORDING" if phase is TrialPhase.RECORDING else "IDLE")
        self.trial_counter_label.setText(f"Trial {self._controller.current_trial_number}")
        self.elapsed_label.setText(f"{self._controller.elapsed_s:.1f}s")
        self.dropped_frames_label.setText(f"Dropped: {self._controller.dropped_frame_count}")

        status = self._controller.rig.sync_status()
        self.sync_label.setText(status.summary)
        per_view = {v.view: v for v in status.views}
        queue_drops = self._controller.per_camera_dropped()
        for view, label in self.camera_drop_labels.items():
            missing = per_view[view].missing_total if view in per_view else 0
            label.setText(f"Dropped {queue_drops.get(view, 0)} / missed {missing}")

        target = self._controller.target_trial_number()
        active = self._controller.active_flags(target) if target is not None else frozenset()
        for code, chip in self.flag_chips.items():
            chip.setStyleSheet(_CHIP_ACTIVE if code in active else _CHIP_INACTIVE)

    def _refresh_preview(self) -> None:
        for label, cam in zip(self.preview_labels, self._controller.rig.cameras):
            frame = cam.controller.latest_frame
            if frame is not None:
                label.setPixmap(
                    frame_to_pixmap(frame).scaled(
                        label.width(), label.height(), Qt.AspectRatioMode.KeepAspectRatio
                    )
                )
