"""Orchestrates capture, writing, and trial state for one locked session on
a multi-camera rig (invariant 1).

Deliberately plain Python with no Qt dependency, so the whole recording
lifecycle is testable without a display. The GUI is a thin shell that
renders this controller's state and forwards keypresses to it; recording
integrity does not depend on the GUI thread (invariant 4).

Multi-camera specifics (CLAUDE.md "Multi-camera sync"):

- **Common window.** A trial starts at the first trigger index every camera
  has in its pre-roll, and stops at the last index any camera delivered when
  the stop was requested. Lagging cameras are given ``sync.stop_wait_s`` to
  reach it. Every view's video therefore covers the same trigger pulses, and
  any frame a camera is missing inside the window is counted.
- **Per-trial files.** One video + timestamp sidecar per view, one
  ``*.sync.csv`` aligning all views by trigger index, and per-camera rows in
  ``camera_stats.csv``.
- ``trials.csv`` keeps the shared schema: ``n_frames`` = trigger indices with
  a frame from *every* camera, ``dropped_frames`` = all queue drops plus all
  missing frames across cameras, ``achieved_fps`` = mean over cameras.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Callable, Mapping

from app.config import AppConfig
from behavior_schema.timestamps import write_timestamps_csv
from behavior_schema.trials import TrialRecord, write_trials_csv
from capture.frame import Frame
from capture.frame_queue import BoundedFrameQueue
from capture.trial_state_machine import TrialPhase, TrialStateMachine, TrialToggleAction
from capture.writer import WriterThread
from rig.camera_rig import CameraRig, RigCamera
from rig.sync_output import LoggingSyncOutput, SyncOutput
from storage.naming import trial_sync_filename, trial_timestamps_filename, trial_video_filename
from storage.sync_files import CameraTrialStats, ViewFrame, write_camera_stats_csv, write_sync_csv
from storage.trial_record import build_trial_record

logger = logging.getLogger(__name__)

_WRITER_JOIN_TIMEOUT_S = 30


@dataclass
class _ActiveView:
    cam: RigCamera
    queue: BoundedFrameQueue
    writer: WriterThread
    codec: str
    preroll_frames: int  # frames written before the start keypress


@dataclass
class _ActiveTrial:
    number: int
    wall_start: datetime
    start_index: int | None
    views: list[_ActiveView]


class RecordingSessionController:
    def __init__(
        self,
        session_dir: Path,
        animal_id: str,
        project_name: str,
        date: str,
        initials: str,
        config: AppConfig,
        state_machine: TrialStateMachine,
        rig: CameraRig,
        codecs: Mapping[str, str] | None = None,
        sync_output: SyncOutput | None = None,
        wall_clock: Callable[[], datetime] = datetime.now,
    ) -> None:
        self._session_dir = Path(session_dir)
        self._animal_id = animal_id
        self._project_name = project_name
        self._date = date
        self._initials = initials
        self._config = config
        self._state_machine = state_machine
        self._rig = rig
        # view -> codec actually used (after probing); default from config
        self._codecs = dict(codecs or {})
        self._sync_output = sync_output or LoggingSyncOutput()
        self._wall_clock = wall_clock

        self._flags: dict[int, set[str]] = {}
        self._notes: dict[int, str] = {}
        self._trial_records: dict[int, TrialRecord] = {}
        self._camera_stats: dict[int, list[CameraTrialStats]] = {}
        self._active: _ActiveTrial | None = None
        self._last_queue_drops: dict[str, int] = {v: 0 for v in rig.views}

    # -- read-only state for the GUI to render --

    @property
    def phase(self) -> TrialPhase:
        return self._state_machine.phase

    @property
    def current_trial_number(self) -> int:
        return self._state_machine.current_trial_number

    @property
    def elapsed_s(self) -> float:
        return self._state_machine.elapsed_s

    @property
    def rig(self) -> CameraRig:
        return self._rig

    @property
    def session_dir(self) -> Path:
        return self._session_dir

    def per_camera_dropped(self) -> dict[str, int]:
        """Writer-queue drops per view for the current (or last) trial."""
        if self._active is not None:
            return {av.cam.view_name: av.queue.dropped_count for av in self._active.views}
        return dict(self._last_queue_drops)

    @property
    def dropped_frame_count(self) -> int:
        return sum(self.per_camera_dropped().values())

    def target_trial_number(self) -> int | None:
        """Currently recording trial if active, else most recently completed
        (CLAUDE.md "Trial annotation": target trial)."""
        if self._state_machine.phase is TrialPhase.RECORDING:
            return self._state_machine.current_trial_number
        if self._trial_records:
            return max(self._trial_records)
        return None

    def active_flags(self, trial_number: int) -> frozenset[str]:
        return frozenset(self._flags.get(trial_number, set()))

    def trial_records(self) -> list[TrialRecord]:
        return [self._trial_records[n] for n in sorted(self._trial_records)]

    def camera_stats(self) -> list[CameraTrialStats]:
        return [s for n in sorted(self._camera_stats) for s in self._camera_stats[n]]

    # -- trial control --

    def toggle_trial(self) -> TrialToggleAction:
        if (
            self._state_machine.phase is TrialPhase.IDLE
            and self._state_machine.current_trial_number >= self._config.storage.max_trials_per_session
        ):
            logger.warning("max_trials_per_session reached; not starting another trial")
            return TrialToggleAction.REFUSED_MAX_TRIALS
        result = self._state_machine.request_toggle()
        if result.action is TrialToggleAction.STARTED:
            self._start_recording(result.trial_number)
        elif result.action is TrialToggleAction.STOPPED:
            self._stop_recording(result.trial_number)
        return result.action

    def tick(self) -> None:
        """Periodic call (GUI timer): advances max-duration / stop-condition
        auto-stop and finalizes the recording the same way a manual stop does."""
        was_recording = self._state_machine.phase is TrialPhase.RECORDING
        trial_number = self._state_machine.current_trial_number
        self._state_machine.tick()
        if was_recording and self._state_machine.phase is TrialPhase.IDLE:
            self._stop_recording(trial_number)

    def toggle_flag(self, reason_code: str) -> None:
        """Reason-code hotkey handler. Toggles on the target trial and
        re-persists trials.csv immediately if that trial has already
        finished (live flags: annotation is never blocking)."""
        trial_number = self.target_trial_number()
        if trial_number is None:
            return
        flags = self._flags.setdefault(trial_number, set())
        flags.symmetric_difference_update({reason_code})

        record = self._trial_records.get(trial_number)
        if record is not None:
            self._trial_records[trial_number] = replace(record, flags=frozenset(flags))
            self._persist_trials_csv()

    def set_note(self, trial_number: int, note: str) -> None:
        self._notes[trial_number] = note
        record = self._trial_records.get(trial_number)
        if record is not None:
            self._trial_records[trial_number] = replace(record, note=note)
            self._persist_trials_csv()

    def discard_last(self) -> int | None:
        """Ctrl+Delete: removes the last completed trial's videos, sidecars,
        sync table and records. Returns the discarded trial number, or None."""
        outcome = self._state_machine.discard_last()
        if outcome is None:
            return None

        n = outcome.trial_number
        self._trial_records.pop(n, None)
        self._flags.pop(n, None)
        self._notes.pop(n, None)
        self._camera_stats.pop(n, None)
        for path in self._trial_paths(n):
            path.unlink(missing_ok=True)

        self._persist_trials_csv()
        self._persist_camera_stats()
        return n

    # -- names --

    def _video_path(self, view: str, n: int) -> Path:
        return self._session_dir / trial_video_filename(
            self._animal_id, self._date, view, n, self._config.storage.modality
        )

    def _timestamps_path(self, view: str, n: int) -> Path:
        return self._session_dir / trial_timestamps_filename(
            self._animal_id, self._date, view, n, self._config.storage.modality
        )

    def _sync_path(self, n: int) -> Path:
        return self._session_dir / trial_sync_filename(
            self._animal_id, self._date, n, self._config.storage.modality
        )

    def _trial_paths(self, n: int) -> list[Path]:
        paths = [self._sync_path(n)]
        for view in self._rig.views:
            paths += [self._video_path(view, n), self._timestamps_path(view, n)]
        return paths

    # -- recording --

    def _codec(self, cam: RigCamera) -> str:
        return self._codecs.get(cam.view_name) or self._config.codec_for(cam.config)

    def _start_recording(self, trial_number: int) -> None:
        wall_start = self._wall_clock()
        self._flags.setdefault(trial_number, set())
        cap = self._config.capture

        queues: dict[str, BoundedFrameQueue] = {}
        prerolls: dict[str, list[Frame]] = {}
        for cam in self._rig.cameras:
            q = BoundedFrameQueue(maxsize=cap.queue_maxsize)
            queues[cam.view_name] = q
            prerolls[cam.view_name] = cam.controller.begin_recording(q)

        # Common start: the earliest trigger every camera has buffered.
        firsts = [p[0].trigger_index for p in prerolls.values() if p]
        start_index = max(firsts) if firsts else None

        views: list[_ActiveView] = []
        start_hw: dict[str, int] = {}
        for cam in self._rig.cameras:
            preroll = prerolls[cam.view_name]
            if start_index is not None:
                preroll = [f for f in preroll if f.trigger_index >= start_index]
            if preroll:
                start_hw[cam.view_name] = preroll[0].hardware_timestamp_ns
            codec = self._codec(cam)
            writer = WriterThread(
                frame_queue=queues[cam.view_name],
                output_path=self._video_path(cam.view_name, trial_number),
                width=cap.width,
                height=cap.height,
                fps=cap.fps,
                codec=codec,
                crf=self._config.encoder.crf,
                pixel_format=self._config.encoder.pixel_format,
                preroll_frames=preroll,
            )
            writer.start()
            views.append(_ActiveView(cam, queues[cam.view_name], writer, codec, len(preroll)))

        self._active = _ActiveTrial(trial_number, wall_start, start_index, views)
        self._notify(self._sync_output.on_trial_start, trial_number, start_index, start_hw)
        logger.info("trial %d started at trigger %s", trial_number, start_index)

    def _stop_recording(self, trial_number: int) -> None:
        outcome = self._state_machine.last_outcome
        active = self._active
        assert outcome is not None and outcome.trial_number == trial_number
        assert active is not None and active.number == trial_number
        self._active = None

        # Common stop: the latest trigger any camera has delivered.
        lasts = [av.cam.controller.last_index for av in active.views]
        stop_index = max((i for i in lasts if i is not None), default=-1)
        events = [av.cam.controller.end_recording(stop_index) for av in active.views]
        deadline = time.monotonic() + self._config.sync.stop_wait_s
        for av, done in zip(active.views, events):
            if not done.wait(max(0.0, deadline - time.monotonic())):
                logger.warning("%s did not reach stop trigger %d in time", av.cam.view_name, stop_index)
                av.cam.controller.detach_sink()

        errors: list[Exception] = []
        for av in active.views:
            av.writer.stop()
        for av in active.views:
            av.writer.join(timeout=_WRITER_JOIN_TIMEOUT_S)
            try:
                av.writer.raise_if_failed()
            except Exception as exc:  # noqa: BLE001 -- finish every view, then raise
                logger.error("writer failed for %s: %s", av.cam.view_name, exc)
                errors.append(exc)

        per_view: dict[str, dict[int, ViewFrame]] = {}
        for av in active.views:
            rows = av.writer.timestamp_rows
            write_timestamps_csv(self._timestamps_path(av.cam.view_name, trial_number), rows)
            per_view[av.cam.view_name] = {
                idx: ViewFrame(row.frame_index, row.hardware_timestamp_ns, row.frame_id)
                for row, idx in zip(rows, av.writer.trigger_indices)
            }

        start_index = active.start_index
        if start_index is None:
            written = [i for frames in per_view.values() for i in frames]
            start_index = min(written) if written else stop_index
        window = range(start_index, stop_index + 1)
        write_sync_csv(self._sync_path(trial_number), self._rig.views, start_index, stop_index, per_view)

        stats: list[CameraTrialStats] = []
        for av in active.views:
            frames = per_view[av.cam.view_name]
            # Frames the writer queue dropped were delivered by the camera, so
            # they are queue drops, not missed triggers: don't count them twice.
            not_written = sum(1 for i in window if i not in frames)
            stats.append(
                CameraTrialStats(
                    trial_number=trial_number,
                    view=av.cam.view_name,
                    serial=av.cam.config.serial,
                    n_frames=len(frames),
                    missing_triggers=max(0, not_written - av.queue.dropped_count),
                    queue_dropped=av.queue.dropped_count,
                    codec=av.codec,
                )
            )
        self._camera_stats[trial_number] = stats
        self._last_queue_drops = {s.view: s.queue_dropped for s in stats}

        complete = sum(1 for i in window if all(i in f for f in per_view.values()))
        dropped = sum(s.queue_dropped + s.missing_triggers for s in stats)
        # Pre-roll frames were captured before the trial clock started, so
        # they are left out of the rate.
        preroll = {av.cam.view_name: av.preroll_frames for av in active.views}
        fps_samples = [
            (s.n_frames - preroll[s.view]) / outcome.duration_s for s in stats if outcome.duration_s > 0
        ]
        record = build_trial_record(
            outcome,
            active.wall_start,
            flags=frozenset(self._flags.get(trial_number, set())),
            note=self._notes.get(trial_number, ""),
            n_frames=complete,
            dropped_frames=dropped,
            achieved_fps=sum(fps_samples) / len(fps_samples) if fps_samples else 0.0,
        )
        self._trial_records[trial_number] = record
        self._persist_trials_csv()
        self._persist_camera_stats()

        stop_hw = {
            view: frames[stop_index].hardware_timestamp_ns
            for view, frames in per_view.items()
            if stop_index in frames
        }
        self._notify(self._sync_output.on_trial_stop, trial_number, stop_index, stop_hw)
        logger.info(
            "trial %d stopped: %.1fs, triggers %d-%d, complete=%d, dropped=%d, auto_flags=%s",
            trial_number, outcome.duration_s, start_index, stop_index, complete, dropped, outcome.auto_flags,
        )
        if errors:
            raise errors[0]

    def _notify(self, fn: Callable[..., None], *args: object) -> None:
        try:
            fn(*args)
        except Exception:  # noqa: BLE001 -- invariant 4
            logger.exception("sync output hook failed")

    def _persist_trials_csv(self) -> None:
        write_trials_csv(self._session_dir / "trials.csv", self.trial_records())

    def _persist_camera_stats(self) -> None:
        write_camera_stats_csv(self._session_dir / "camera_stats.csv", self.camera_stats())
