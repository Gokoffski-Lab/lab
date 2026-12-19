"""Live cross-camera sync health for the recording screen.

Fed by ``CaptureController`` listeners with already-indexed frames (see
``rig/trigger_index.py``). It never touches the recording path: ``on_frame``
appends to a bounded deque under a short lock, and all analysis happens in
``status()``, called from the GUI timer.

What it checks over a recent window (``window_s``):

- **Missing triggers**: a trigger index that some camera delivered and another
  did not. With a shared hardware trigger, every camera should deliver every
  index.
- **Interval jitter**: for consecutive indices k, k+1 present on all cameras,
  the spread across cameras of their own hardware-timestamp intervals. With
  a shared trigger these agree to microseconds. A large spread means a camera
  is free-running or the trigger wiring is wrong.
- **Liveness**: a camera that has delivered nothing for ``lost_after_s``.

It also keeps cumulative per-camera counters (missing triggers, frame-ID gaps)
for the session.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Sequence

from capture.frame import Frame


class SyncState(Enum):
    WAITING = "waiting"  # no frames yet
    OK = "ok"
    DEGRADED = "degraded"
    LOST = "lost"


@dataclass(frozen=True)
class ViewSync:
    view: str
    frames: int
    missing_in_window: int
    missing_total: int
    frame_id_gaps: int
    last_frame_age_s: float | None


@dataclass(frozen=True)
class SyncStatus:
    state: SyncState
    views: tuple[ViewSync, ...]
    max_interval_spread_ms: float
    reason: str

    @property
    def summary(self) -> str:
        text = f"Sync: {self.state.value.upper()}"
        return f"{text} ({self.reason})" if self.reason else text


class _ViewState:
    __slots__ = ("recent", "frames", "missing_total", "frame_id_gaps", "last_index", "last_frame_id", "last_seen_s")

    def __init__(self, maxlen: int) -> None:
        self.recent: deque[tuple[int, int]] = deque(maxlen=maxlen)  # (trigger_index, hw_ns)
        self.frames = 0
        self.missing_total = 0
        self.frame_id_gaps = 0
        self.last_index: int | None = None
        self.last_frame_id: int | None = None
        self.last_seen_s: float | None = None


class SyncMonitor:
    def __init__(
        self,
        views: Sequence[str],
        fps: float,
        tolerance_ms: float,
        window_s: float,
        lost_after_s: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not views:
            raise ValueError("SyncMonitor needs at least one view")
        self._views = tuple(views)
        self._tolerance_ms = tolerance_ms
        self._lost_after_s = lost_after_s
        self._clock = clock
        maxlen = max(4, round(window_s * fps))
        self._lock = threading.Lock()
        self._state = {v: _ViewState(maxlen) for v in self._views}

    def reset(self) -> None:
        """Forget everything; called when the rig (re)starts streaming."""
        with self._lock:
            maxlen = next(iter(self._state.values())).recent.maxlen or 4
            self._state = {v: _ViewState(maxlen) for v in self._views}

    # -- capture threads -----------------------------------------------------

    def on_frame(self, view: str, frame: Frame) -> None:
        now = self._clock()
        with self._lock:
            st = self._state.get(view)
            if st is None:
                return
            idx = frame.trigger_index
            if st.last_index is not None and idx > st.last_index + 1:
                st.missing_total += idx - st.last_index - 1
            if st.last_frame_id is not None and frame.frame_id != st.last_frame_id + 1:
                st.frame_id_gaps += 1
            st.recent.append((idx, frame.hardware_timestamp_ns))
            st.frames += 1
            st.last_index = idx
            st.last_frame_id = frame.frame_id
            st.last_seen_s = now

    # -- GUI thread ----------------------------------------------------------

    def status(self) -> SyncStatus:
        now = self._clock()
        with self._lock:
            snap = {
                v: (list(st.recent), st.frames, st.missing_total, st.frame_id_gaps, st.last_seen_s)
                for v, st in self._state.items()
            }

        if all(frames == 0 for _, frames, _, _, _ in snap.values()):
            views = tuple(ViewSync(v, 0, 0, 0, 0, None) for v in self._views)
            return SyncStatus(SyncState.WAITING, views, 0.0, "no frames yet")

        index_maps = {v: dict(recent) for v, (recent, *_rest) in snap.items()}
        populated = [m for m in index_maps.values() if m]
        lo = max(min(m) for m in populated) if populated else 0
        hi = min(max(m) for m in populated) if populated else -1
        union: set[int] = set()
        for m in index_maps.values():
            union.update(i for i in m if lo <= i <= hi)

        view_rows: list[ViewSync] = []
        reasons: list[str] = []
        for v in self._views:
            recent, frames, missing_total, gaps, last_seen = snap[v]
            m = index_maps[v]
            in_range = sum(1 for i in m if lo <= i <= hi)
            missing_window = len(union) - in_range if m else len(union)
            age = None if last_seen is None else now - last_seen
            view_rows.append(ViewSync(v, frames, missing_window, missing_total, gaps, age))
            if age is None or age > self._lost_after_s:
                reasons.append(f"{v}: no frames")
            elif missing_window:
                reasons.append(f"{v}: {missing_window} missing")

        spread_ms = self._max_interval_spread_ms(index_maps, lo, hi)
        lost = any(r.last_frame_age_s is None or r.last_frame_age_s > self._lost_after_s for r in view_rows)
        if lost:
            state = SyncState.LOST
        elif any(r.missing_in_window for r in view_rows) or spread_ms > self._tolerance_ms:
            state = SyncState.DEGRADED
            if spread_ms > self._tolerance_ms:
                reasons.append(f"interval spread {spread_ms:.2f} ms")
        else:
            state = SyncState.OK
        return SyncStatus(state, tuple(view_rows), spread_ms, "; ".join(reasons))

    @staticmethod
    def _max_interval_spread_ms(index_maps: dict[str, dict[int, int]], lo: int, hi: int) -> float:
        if len(index_maps) < 2:
            return 0.0
        maps = list(index_maps.values())
        worst = 0
        for k in range(lo, hi):
            intervals = []
            for m in maps:
                a, b = m.get(k), m.get(k + 1)
                if a is None or b is None:
                    break
                intervals.append(b - a)
            else:
                spread = max(intervals) - min(intervals)
                worst = max(worst, spread)
        return worst / 1e6
