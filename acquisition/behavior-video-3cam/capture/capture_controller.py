"""Wires one CameraBackend's frame callback to the trigger indexer, the
pre-roll buffer, a latest-frame slot for preview, passive listeners (the sync
monitor) and, while a trial is recording, the writer's bounded queue.

Recording integrity is independent of everything else (invariant 4): this
class has no dependency on the GUI or the trial state machine, and a failing
listener can never stop a frame from reaching the writer.

Trial boundaries are set by trigger index so that every camera's file covers
the same trigger pulses (CLAUDE.md "Multi-camera sync"):

- ``begin_recording`` snapshots the pre-roll and attaches the sink under one
  lock, so no frame can fall between the snapshot and the first live frame.
- ``end_recording(stop_index)`` keeps forwarding until this camera has
  delivered ``stop_index`` and then detaches itself. The caller waits on the
  returned event (bounded) for all cameras.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import replace
from typing import Callable

from capture.camera_backend import CameraBackend
from capture.frame import Frame
from capture.frame_queue import BoundedFrameQueue
from capture.preroll_buffer import PreRollBuffer
from rig.trigger_index import RigTriggerClock, TriggerIndexer

logger = logging.getLogger(__name__)

FrameListener = Callable[[str, Frame], None]


class CaptureController:
    def __init__(
        self,
        camera: CameraBackend,
        preroll_duration_s: float,
        fps: float,
        view_name: str = "",
    ) -> None:
        self._camera = camera
        self.view_name = view_name or camera.serial
        self._fps = fps
        self.preroll = PreRollBuffer(duration_s=preroll_duration_s, fps=fps)
        self._latest_frame_lock = threading.Lock()
        self._latest_frame: Frame | None = None
        self._sink_lock = threading.Lock()
        self._sink: BoundedFrameQueue | None = None
        self._stop_index: int | None = None
        self._stop_event: threading.Event | None = None
        self._listeners: list[FrameListener] = []
        self._indexer: TriggerIndexer | None = None
        self._host_clock_ns: Callable[[], int] = time.perf_counter_ns
        self._frames_received = 0

    @property
    def camera(self) -> CameraBackend:
        return self._camera

    # -- lifecycle -----------------------------------------------------------

    def start(self, trigger_clock: RigTriggerClock | None = None) -> None:
        """Opens (idempotent) and starts streaming. ``trigger_clock`` is shared
        by every camera of a rig; a standalone controller makes its own."""
        if trigger_clock is None:
            trigger_clock = RigTriggerClock(period_ns=round(1e9 / self._fps))
        self._indexer = TriggerIndexer(trigger_clock)
        self._host_clock_ns = trigger_clock.host_clock_ns
        self._camera.open()
        self._camera.start_streaming(self._on_frame)

    def stop(self) -> None:
        self._camera.stop_streaming()
        self._camera.close()

    def add_listener(self, listener: FrameListener) -> None:
        """Called from the capture thread with every indexed frame. Must be
        fast and must not block; exceptions are logged and swallowed."""
        self._listeners.append(listener)

    # -- trial boundaries ----------------------------------------------------

    def begin_recording(self, sink: BoundedFrameQueue) -> list[Frame]:
        """Attaches ``sink`` and returns the pre-roll snapshot, atomically."""
        with self._sink_lock:
            snapshot = self.preroll.snapshot()
            self._sink = sink
            self._stop_index = None
            self._stop_event = None
        return snapshot

    def end_recording(self, stop_index: int) -> threading.Event:
        """Forwards frames up to and including ``stop_index`` then detaches.
        The returned event is set once detached."""
        done = threading.Event()
        with self._sink_lock:
            last = self.last_index
            if self._sink is None or (last is not None and last >= stop_index):
                self._sink = None
                done.set()
            else:
                self._stop_index = stop_index
                self._stop_event = done
        return done

    def attach_sink(self, sink: BoundedFrameQueue) -> None:
        """Begins forwarding frames to ``sink`` with no pre-roll handling."""
        with self._sink_lock:
            self._sink = sink
            self._stop_index = None
            self._stop_event = None

    def detach_sink(self) -> None:
        with self._sink_lock:
            self._sink = None
            if self._stop_event is not None:
                self._stop_event.set()
            self._stop_index = None
            self._stop_event = None

    # -- state ---------------------------------------------------------------

    @property
    def latest_frame(self) -> Frame | None:
        """For preview only (invariant 5): reads the latest frame rather
        than consuming the write queue."""
        with self._latest_frame_lock:
            return self._latest_frame

    @property
    def last_index(self) -> int | None:
        return self._indexer.last_index if self._indexer is not None else None

    @property
    def missing_triggers(self) -> int:
        return self._indexer.missing_triggers if self._indexer is not None else 0

    @property
    def frames_received(self) -> int:
        return self._frames_received

    # -- capture thread ------------------------------------------------------

    def _on_frame(self, frame: Frame) -> None:
        arrival_ns = self._host_clock_ns()
        if self._indexer is not None:
            frame = replace(frame, trigger_index=self._indexer.assign(frame, arrival_ns))
        self._frames_received += 1
        with self._latest_frame_lock:
            self._latest_frame = frame

        with self._sink_lock:
            self.preroll.push(frame)
            sink = self._sink
            if sink is not None:
                stop = self._stop_index
                if stop is None or frame.trigger_index <= stop:
                    sink.put_or_drop(frame)
                if stop is not None and frame.trigger_index >= stop:
                    self._sink = None
                    self._stop_index = None
                    if self._stop_event is not None:
                        self._stop_event.set()
                    self._stop_event = None

        for listener in self._listeners:
            try:
                listener(self.view_name, frame)
            except Exception:  # noqa: BLE001 -- invariant 4
                logger.exception("frame listener failed on %s", self.view_name)
