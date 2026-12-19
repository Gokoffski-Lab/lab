"""Recording screen on the 3-camera mock rig: one preview and drop readout
per camera, sync status, spacebar control, reason-code hotkeys, flag chips.
Thin rendering over RecordingSessionController."""

from __future__ import annotations

import time

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent

from capture.trial_state_machine import TrialPhase
from gui.recording_screen import _CHIP_ACTIVE, _CHIP_INACTIVE, RecordingScreen
from paradigms.paradigm import ReasonCode

from helpers import VIEWS, make_session, teardown, wait_until

REASON_CODES = (
    ReasonCode(key="O", code="out_of_view", label="Animal left the field of view"),
    ReasonCode(key="E", code="experimenter_error", label="Handling/placement error"),
)


def _make_screen(tmp_path):
    session, rig, clock = make_session(tmp_path)
    screen = RecordingScreen(session, REASON_CODES, preview_fps=15)
    return screen, session, rig, clock


def _key_event(key, text="", modifiers=Qt.KeyboardModifier.NoModifier):
    return QKeyEvent(QEvent.Type.KeyPress, key, modifiers, text)


def test_one_preview_and_drop_readout_per_camera(qapp, tmp_path):
    screen, session, rig, clock = _make_screen(tmp_path)
    try:
        assert len(screen.preview_labels) == 3
        assert set(screen.camera_drop_labels) == set(VIEWS)
        assert wait_until(lambda: all(c.controller.latest_frame is not None for c in rig.cameras))
        screen._on_timer()
        assert all(not label.pixmap().isNull() for label in screen.preview_labels)
        assert screen.camera_drop_labels["top"].text().startswith("Dropped 0")
    finally:
        teardown(rig, clock)


def test_sync_status_is_shown(qapp, tmp_path):
    screen, session, rig, clock = _make_screen(tmp_path)
    try:
        assert wait_until(lambda: all(c.controller.frames_received > 20 for c in rig.cameras))
        screen._on_timer()
        assert screen.sync_label.text().startswith("Sync: OK"), screen.sync_label.text()
    finally:
        teardown(rig, clock)


def test_spacebar_starts_and_stops_a_trial(qapp, tmp_path):
    screen, session, rig, clock = _make_screen(tmp_path)
    try:
        screen.keyPressEvent(_key_event(Qt.Key.Key_Space))
        assert session.phase is TrialPhase.RECORDING
        assert screen.state_label.text() == "RECORDING"
        assert screen.trial_counter_label.text() == "Trial 1"

        screen.keyPressEvent(_key_event(Qt.Key.Key_Space))  # within min duration
        assert "minimum trial duration" in screen.message_label.text()

        time.sleep(0.3)
        screen.keyPressEvent(_key_event(Qt.Key.Key_Space))
        assert session.phase is TrialPhase.IDLE
        assert screen.state_label.text() == "IDLE"
        assert len(list(tmp_path.glob("*.mp4"))) == 3
    finally:
        teardown(rig, clock)


def test_reason_code_hotkey_toggles_flag_and_chip_style(qapp, tmp_path):
    screen, session, rig, clock = _make_screen(tmp_path)
    try:
        screen.keyPressEvent(_key_event(Qt.Key.Key_Space))
        screen.keyPressEvent(_key_event(Qt.Key.Key_O, text="o"))
        assert session.active_flags(1) == frozenset({"out_of_view"})
        assert screen.flag_chips["out_of_view"].styleSheet() == _CHIP_ACTIVE
        assert screen.flag_chips["experimenter_error"].styleSheet() == _CHIP_INACTIVE

        screen.keyPressEvent(_key_event(Qt.Key.Key_O, text="O"))
        assert session.active_flags(1) == frozenset()
        assert screen.flag_chips["out_of_view"].styleSheet() == _CHIP_INACTIVE
    finally:
        time.sleep(0.1)
        screen.keyPressEvent(_key_event(Qt.Key.Key_Space))
        teardown(rig, clock)


def test_ctrl_delete_discards_last_trial(qapp, tmp_path):
    screen, session, rig, clock = _make_screen(tmp_path)
    try:
        screen.keyPressEvent(_key_event(Qt.Key.Key_Space))
        time.sleep(0.3)
        screen.keyPressEvent(_key_event(Qt.Key.Key_Space))
        assert len(session.trial_records()) == 1
        screen.keyPressEvent(_key_event(Qt.Key.Key_Delete, modifiers=Qt.KeyboardModifier.ControlModifier))
        assert session.trial_records() == []
        assert screen.trial_counter_label.text() == "Trial 0"
    finally:
        teardown(rig, clock)


def test_trial_errors_are_shown_on_screen_and_stay(qapp, tmp_path):
    screen, session, rig, clock = _make_screen(tmp_path)
    try:
        def boom():
            raise RuntimeError("ffmpeg exited 1 writing top")

        session.toggle_trial = boom
        screen.keyPressEvent(_key_event(Qt.Key.Key_Space))
        assert "RECORDING ERROR" in screen.message_label.text()
        assert "ffmpeg exited 1" in screen.message_label.text()

        session.tick = boom  # auto-stop that fails to finalize
        screen._on_timer()
        assert "RECORDING ERROR" in screen.message_label.text()
    finally:
        teardown(rig, clock)
