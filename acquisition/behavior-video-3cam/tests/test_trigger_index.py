"""TriggerIndexer / FrameIdUnwrapper: pure logic, no threads."""

from __future__ import annotations

import numpy as np
import pytest

from capture.frame import Frame
from capture.frame_id import FrameIdUnwrapper
from rig.trigger_index import RigTriggerClock, TriggerIndexer

PERIOD = 16_666_667  # 60 fps in ns
IMG = np.zeros((2, 2), dtype=np.uint8)


def _frame(hw_ns, frame_id=0):
    return Frame(image=IMG, hardware_timestamp_ns=hw_ns, frame_id=frame_id)


def test_consecutive_frames_advance_by_one():
    idx = TriggerIndexer(RigTriggerClock(PERIOD))
    got = [idx.assign(_frame(5_000 + k * PERIOD), arrival_ns=k * PERIOD) for k in range(5)]
    assert got == [0, 1, 2, 3, 4]
    assert idx.missing_triggers == 0


def test_gap_in_hardware_time_skips_indices_and_counts_missing():
    idx = TriggerIndexer(RigTriggerClock(PERIOD))
    times = [0, 1, 2, 5, 6]  # pulses 3 and 4 missed
    got = [idx.assign(_frame(t * PERIOD), arrival_ns=t * PERIOD) for t in times]
    assert got == [0, 1, 2, 5, 6]
    assert idx.missing_triggers == 2


def test_cameras_with_different_clock_offsets_get_the_same_indices():
    clock = RigTriggerClock(PERIOD)
    a, b = TriggerIndexer(clock), TriggerIndexer(clock)
    for k in range(10):
        arrival = 1_000_000_000 + k * PERIOD
        assert a.assign(_frame(123 + k * PERIOD), arrival) == b.assign(_frame(9_999_999_999 + k * PERIOD), arrival + 2_000_000)


def test_late_starting_camera_is_anchored_by_arrival():
    clock = RigTriggerClock(PERIOD)
    a, b = TriggerIndexer(clock), TriggerIndexer(clock)
    for k in range(3):
        a.assign(_frame(k * PERIOD), arrival_ns=k * PERIOD)
    # b's first frame arrives at pulse 3 (with 3 ms transfer latency)
    assert b.assign(_frame(42), arrival_ns=3 * PERIOD + 3_000_000) == 3


def test_drift_does_not_accumulate():
    # 100 ppm fast clock over 5 min at 60 fps: 30 ms total, but each step is tiny.
    idx = TriggerIndexer(RigTriggerClock(PERIOD))
    scale = 1 + 100e-6
    last = None
    for k in range(18_000):
        last = idx.assign(_frame(int(k * PERIOD * scale)), arrival_ns=k * PERIOD)
    assert last == 17_999
    assert idx.missing_triggers == 0


def test_double_trigger_never_repeats_an_index():
    idx = TriggerIndexer(RigTriggerClock(PERIOD))
    assert idx.assign(_frame(0), 0) == 0
    assert idx.assign(_frame(1_000), 1_000) == 1
    assert idx.irregular_intervals == 1


def test_period_must_be_positive():
    with pytest.raises(ValueError):
        RigTriggerClock(0)


def test_frame_id_unwrapper_handles_16_bit_wrap():
    u = FrameIdUnwrapper(bits=16)
    raw = [65533, 65534, 65535, 0, 1, 2]
    assert [u.unwrap(r) for r in raw] == [65533, 65534, 65535, 65536, 65537, 65538]


def test_frame_id_unwrapper_handles_multiple_wraps_and_reset():
    u = FrameIdUnwrapper(bits=16)
    out = [u.unwrap(k % 65536) for k in range(0, 3 * 65536, 1000)]
    assert out == sorted(out)
    u.reset()
    assert u.unwrap(5) == 5


def test_frame_id_unwrapper_passthrough_for_64_bit():
    u = FrameIdUnwrapper(bits=None)
    assert u.unwrap(10) == 10 and u.unwrap(3) == 3
