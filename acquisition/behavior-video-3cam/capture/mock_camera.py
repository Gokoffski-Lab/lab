"""Synthetic camera backend. The whole app must run against this with zero
hardware attached (CLAUDE.md invariant 2).

Frames are Mono8 (single-channel uint8), matching the real camera's pixel
format. A moving diagonal gradient makes frame order/identity visually and
numerically verifiable in tests without needing real video content.

Two modes:

- **Free-running** (no ``trigger_clock``): own timer thread, as before.
- **Triggered** (``trigger_clock`` given): each camera has its own capture
  thread that waits for pulses from a shared ``MockTriggerClock``, so three
  MockCameras behave like three hardware-triggered cameras. Each camera has
  its own clock offset and drift (``clock_ppm``), like real cameras, plus
  optional timestamp ``jitter_ns`` and ``drop_triggers`` (pulses the camera
  misses) for testing the sync monitor.
"""

from __future__ import annotations

import random
import threading
import time
from collections import deque
from typing import Iterable

import numpy as np

from capture.camera_backend import CameraBackend, CameraError, FrameCallback, SyncInfo
from capture.frame import Frame


class MockTriggerClock:
    """Shared trigger pulse train, standing in for the master camera's
    output line or an external TTL generator."""

    def __init__(self, fps: float) -> None:
        self._period_s = 1.0 / fps
        self._cond = threading.Condition()
        self._tick = -1
        # Recent pulses, so a camera thread the OS scheduled late still sees
        # every pulse: real camera hardware exposes on each one regardless of
        # what the host is doing.
        self._history: deque[tuple[int, int]] = deque(maxlen=256)
        self._running = False
        self._thread: threading.Thread | None = None

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> None:
        with self._cond:
            if self._running:
                return
            self._running = True
        self._thread = threading.Thread(target=self._run, name="MockTriggerClock", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        with self._cond:
            self._running = False
            self._cond.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None

    def current_tick(self) -> int:
        with self._cond:
            return self._tick

    def wait_for_ticks(self, after: int, timeout: float) -> list[tuple[int, int]]:
        """Blocks until there are pulses newer than ``after``. Returns them as
        (tick, time_ns) in order, or [] on timeout / clock stopped."""
        with self._cond:
            if not self._cond.wait_for(lambda: self._tick > after or not self._running, timeout):
                return []
            return [(t, ns) for t, ns in self._history if t > after]

    def _run(self) -> None:
        # A hardware pulse generator is exact: pulse k happens at
        # start + k * period no matter how late this thread gets scheduled.
        # Pulses are stamped with that ideal time and, after a scheduling
        # stall, emitted back to back to catch up, like a camera delivering
        # late frames it did capture on time. (Stamping the thread's actual
        # wake time instead makes a slow CI runner look like missed triggers.)
        period_ns = round(self._period_s * 1e9)
        start_ns = time.perf_counter_ns()
        with self._cond:
            first = self._tick + 1  # a restarted clock continues the count
        tick = first - 1
        while True:
            tick += 1
            pulse_ns = start_ns + (tick - first) * period_ns
            sleep_s = (pulse_ns - time.perf_counter_ns()) / 1e9
            if sleep_s > 0:
                time.sleep(sleep_s)
            with self._cond:
                if not self._running:
                    return
                self._tick = tick
                self._history.append((tick, pulse_ns))
                self._cond.notify_all()


class MockCamera(CameraBackend):
    def __init__(
        self,
        serial: str,
        width: int,
        height: int,
        fps: float,
        *,
        trigger_clock: MockTriggerClock | None = None,
        drives_clock: bool = False,
        sync_info: SyncInfo | None = None,
        clock_offset_ns: int = 0,
        clock_ppm: float = 0.0,
        jitter_ns: int = 0,
        drop_triggers: Iterable[int] = (),
        fail_open: bool = False,
        user_set_ok: bool = True,
    ) -> None:
        self._serial = serial
        self._width = width
        self._height = height
        self._fps = fps
        self._trigger_clock = trigger_clock
        self._drives_clock = drives_clock
        self._sync_info = sync_info
        self._clock_offset_ns = clock_offset_ns
        self._clock_scale = 1.0 + clock_ppm * 1e-6
        self._jitter_ns = jitter_ns
        self._drop_triggers = set(drop_triggers)
        self._fail_open = fail_open
        self._user_set_ok = user_set_ok
        self._rng = random.Random(serial)
        self._is_open = False
        self._is_streaming = False
        self._user_set_loaded: str | None = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._next_frame_id = 0
        self.start_order_stamp: int | None = None  # set by start_streaming, for tests

    _start_counter = 0
    _start_counter_lock = threading.Lock()

    def open(self) -> None:
        if self._fail_open:
            raise CameraError(f"mock camera {self._serial} configured to fail open")
        self._is_open = True

    def close(self) -> None:
        if self._is_streaming:
            self.stop_streaming()
        self._is_open = False

    @property
    def is_open(self) -> bool:
        return self._is_open

    def load_user_set(self, user_set_name: str) -> bool:
        self._user_set_loaded = user_set_name
        return self._user_set_ok

    def sync_info(self) -> SyncInfo | None:
        return self._sync_info

    def frame_size(self) -> tuple[int, int] | None:
        return (self._width, self._height)

    def start_streaming(self, on_frame: FrameCallback) -> None:
        if self._is_streaming:
            return
        with MockCamera._start_counter_lock:
            MockCamera._start_counter += 1
            self.start_order_stamp = MockCamera._start_counter
        self._stop_event.clear()
        self._is_streaming = True
        target = self._run_free if self._trigger_clock is None else self._run_triggered
        self._thread = threading.Thread(
            target=target, args=(on_frame,), name=f"MockCamera-{self._serial}", daemon=True
        )
        self._thread.start()
        if self._trigger_clock is not None and self._drives_clock:
            self._trigger_clock.start()

    def stop_streaming(self) -> None:
        if not self._is_streaming:
            return
        if self._trigger_clock is not None and self._drives_clock:
            self._trigger_clock.stop()
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
        self._is_streaming = False

    @property
    def serial(self) -> str:
        return self._serial

    @property
    def is_streaming(self) -> bool:
        return self._is_streaming

    # -- capture threads -----------------------------------------------------

    def _run_free(self, on_frame: FrameCallback) -> None:
        period_s = 1.0 / self._fps
        next_tick = time.monotonic()
        while not self._stop_event.is_set():
            on_frame(self._make_frame(time.perf_counter_ns()))
            next_tick += period_s
            sleep_for = next_tick - time.monotonic()
            if sleep_for > 0:
                self._stop_event.wait(sleep_for)
            else:
                # Fell behind (e.g. slow callback); resync rather than spin.
                next_tick = time.monotonic()

    def _run_triggered(self, on_frame: FrameCallback) -> None:
        clock = self._trigger_clock
        assert clock is not None
        # A real triggered camera only exposes on pulses that arrive after it
        # starts acquiring; it never sees pulses from before.
        seen = clock.current_tick()
        while not self._stop_event.is_set():
            for tick, tick_ns in clock.wait_for_ticks(seen, timeout=0.1):
                seen = tick
                if tick not in self._drop_triggers:
                    on_frame(self._make_frame(tick_ns))

    def _make_frame(self, true_time_ns: int) -> Frame:
        frame_id = self._next_frame_id
        self._next_frame_id += 1
        x = np.arange(self._width, dtype=np.int64)
        row = ((x + frame_id) % 256).astype(np.uint8)
        image = np.tile(row, (self._height, 1))
        hw = self._clock_offset_ns + int(true_time_ns * self._clock_scale)
        if self._jitter_ns:
            hw += self._rng.randint(-self._jitter_ns, self._jitter_ns)
        return Frame(image=image, hardware_timestamp_ns=hw, frame_id=frame_id)
