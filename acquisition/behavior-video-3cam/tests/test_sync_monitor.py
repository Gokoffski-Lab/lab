"""SyncMonitor: fed synthetic indexed frames with a fake clock."""

from __future__ import annotations

import numpy as np

from capture.frame import Frame
from rig.sync_monitor import SyncMonitor, SyncState

PERIOD = 16_666_667
IMG = np.zeros((2, 2), dtype=np.uint8)
VIEWS = ("top", "left", "right")


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def _monitor(clock):
    return SyncMonitor(VIEWS, fps=60, tolerance_ms=1.0, window_s=1.0, lost_after_s=0.5, clock=clock)


def _feed(mon, view, k, offset_ns=0, jitter_ns=0, frame_id=None):
    mon.on_frame(view, Frame(IMG, offset_ns + k * PERIOD + jitter_ns, k if frame_id is None else frame_id, trigger_index=k))


def test_waiting_before_any_frame():
    assert _monitor(FakeClock()).status().state is SyncState.WAITING


def test_ok_when_all_cameras_deliver_every_trigger():
    clock = FakeClock()
    mon = _monitor(clock)
    for k in range(60):
        for i, v in enumerate(VIEWS):
            _feed(mon, v, k, offset_ns=i * 10**9)
    status = mon.status()
    assert status.state is SyncState.OK, status.reason
    assert status.max_interval_spread_ms < 0.01


def test_degraded_when_one_camera_misses_triggers():
    clock = FakeClock()
    mon = _monitor(clock)
    for k in range(60):
        for v in VIEWS:
            if v == "left" and k in (20, 21):
                continue
            _feed(mon, v, k)
    status = mon.status()
    assert status.state is SyncState.DEGRADED
    left = next(r for r in status.views if r.view == "left")
    assert left.missing_in_window == 2
    assert left.missing_total == 2
    assert "left" in status.reason


def test_degraded_when_a_camera_free_runs():
    # 'right' isn't actually triggered: its intervals wander by ~2 ms.
    clock = FakeClock()
    mon = _monitor(clock)
    for k in range(60):
        _feed(mon, "top", k)
        _feed(mon, "left", k)
        _feed(mon, "right", k, jitter_ns=(2_000_000 if k % 2 else 0))
    status = mon.status()
    assert status.state is SyncState.DEGRADED
    assert status.max_interval_spread_ms > 1.0


def test_lost_when_a_camera_goes_silent():
    clock = FakeClock()
    mon = _monitor(clock)
    for k in range(30):
        for v in VIEWS:
            _feed(mon, v, k)
    clock.t = 1.0
    for k in range(30, 40):
        _feed(mon, "top", k)
        _feed(mon, "left", k)
    status = mon.status()
    assert status.state is SyncState.LOST
    assert "right: no frames" in status.reason


def test_frame_id_gaps_are_counted():
    clock = FakeClock()
    mon = _monitor(clock)
    for k, fid in enumerate([0, 1, 2, 4, 5]):
        _feed(mon, "top", k, frame_id=fid)
    top = next(r for r in mon.status().views if r.view == "top")
    assert top.frame_id_gaps == 1


def test_reset_clears_counters():
    clock = FakeClock()
    mon = _monitor(clock)
    _feed(mon, "top", 0)
    mon.reset()
    assert mon.status().state is SyncState.WAITING


def test_unknown_view_is_ignored():
    mon = _monitor(FakeClock())
    _feed(mon, "bottom", 0)
    assert mon.status().state is SyncState.WAITING
