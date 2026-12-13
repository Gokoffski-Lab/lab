"""Assigns each frame the index of the trigger pulse that produced it.

Why this exists: every camera stamps frames with its *own* clock. Clocks of
separate cameras start at different times and drift apart (typically tens of
ppm, i.e. tens of ms over a 5-minute trial), so raw hardware timestamps from
two cameras can't be compared directly. With a shared hardware trigger,
though, frame *k* on every camera comes from trigger pulse *k*. The trigger
index is that *k*.

How it is computed:

1. **Anchor (once per stream start).** A view's first frame gets
   ``round((arrival - rig_first_arrival) / period)``, where ``arrival`` is host
   monotonic arrival time and ``rig_first_arrival`` is the first arrival of any
   camera in the rig. Host time only picks this one integer; it is never
   recorded as a frame time (invariant 6). In master/slave mode the slaves are
   started first, so every camera's first frame is the master's first pulse
   and the anchor is 0 everywhere.
2. **Advance (every later frame).** ``index = previous + round(dt / period)``,
   where ``dt`` is the difference of this camera's own hardware timestamps.
   A local difference is immune to clock offset and accumulates no drift, and
   a dropped frame shows up as a jump of 2+ instead of 1.

Runs on each camera's capture thread: O(1), no allocation, never blocks.
"""

from __future__ import annotations

import threading
import time
from typing import Callable

from capture.frame import Frame


class RigTriggerClock:
    """Shared anchor for every camera's ``TriggerIndexer`` in one rig.

    A new instance is made for each rig start, so indices restart at 0.
    """

    def __init__(self, period_ns: int, host_clock_ns: Callable[[], int] = time.perf_counter_ns) -> None:
        if period_ns <= 0:
            raise ValueError("period_ns must be positive")
        self.period_ns = int(period_ns)
        self.host_clock_ns = host_clock_ns
        self._lock = threading.Lock()
        self._first_arrival_ns: int | None = None

    def anchor_index(self, arrival_ns: int) -> int:
        with self._lock:
            if self._first_arrival_ns is None:
                self._first_arrival_ns = arrival_ns
                return 0
            first = self._first_arrival_ns
        return round((arrival_ns - first) / self.period_ns)


class TriggerIndexer:
    """Per-camera trigger index assignment. One instance per view per stream."""

    def __init__(self, clock: RigTriggerClock) -> None:
        self._clock = clock
        self._last_index: int | None = None
        self._last_hw_ns: int | None = None
        self.missing_triggers = 0
        self.irregular_intervals = 0

    @property
    def last_index(self) -> int | None:
        return self._last_index

    def assign(self, frame: Frame, arrival_ns: int) -> int:
        hw = frame.hardware_timestamp_ns
        if self._last_index is None or self._last_hw_ns is None:
            index = self._clock.anchor_index(arrival_ns)
        else:
            dt = hw - self._last_hw_ns
            period = self._clock.period_ns
            steps = round(dt / period)
            if steps < 1:
                # Two frames inside one trigger period: double trigger or a
                # timestamp glitch. Never let the index stand still or go back.
                steps = 1
                self.irregular_intervals += 1
            elif abs(dt - steps * period) > period // 4:
                self.irregular_intervals += 1
            self.missing_triggers += steps - 1
            index = self._last_index + steps
        self._last_index = index
        self._last_hw_ns = hw
        return index
