"""Invariant 10 on the 3-camera rig: a 60 s trial at 60 fps on three mock
cameras keeps memory flat and stays in sync. Takes about a minute."""

from __future__ import annotations

import time
import tracemalloc
from dataclasses import replace

from capture.trial_state_machine import TrialTimingConfig
from rig.sync_monitor import SyncState
from storage.sync_files import read_camera_stats_csv

from helpers import make_config, make_session, teardown, wait_until

TRIAL_S = 60.0


def test_60s_three_camera_trial_has_flat_memory_and_full_sync(tmp_path):
    timing = TrialTimingConfig(min_trial_duration_s=1, suspicious_duration_s=2, max_trial_duration_s=600)
    config = make_config(tmp_path, timing=timing)
    config = replace(config, capture=replace(config.capture, width=64, height=48, preroll_buffer_s=1.0))
    controller, rig, clock = make_session(tmp_path, config=config)
    try:
        assert wait_until(lambda: all(c.controller.frames_received > 60 for c in rig.cameras))
        controller.toggle_trial()

        time.sleep(10)
        tracemalloc.start()
        baseline = sum(s.size for s in tracemalloc.take_snapshot().statistics("filename"))
        states = []
        for _ in range(int(TRIAL_S - 10) // 5):
            time.sleep(5)
            states.append(rig.sync_status().state)
        after = sum(s.size for s in tracemalloc.take_snapshot().statistics("filename"))
        tracemalloc.stop()

        controller.toggle_trial()
    finally:
        teardown(rig, clock)

    growth = after - baseline
    # ~9000 frames of bookkeeping (timestamp rows + indices) is well under
    # 2 MB; retaining image buffers would be ~27 MB per camera.
    assert growth < 4_000_000, f"memory grew {growth} bytes"
    assert all(s is SyncState.OK for s in states), states

    stats = read_camera_stats_csv(tmp_path / "camera_stats.csv")
    counts = {s.view: s.n_frames for s in stats}
    assert len(set(counts.values())) == 1, counts
    expected = TRIAL_S * config.capture.fps
    assert abs(next(iter(counts.values())) - expected) < 0.05 * expected
    assert all(s.missing_triggers == 0 and s.queue_dropped == 0 for s in stats), stats
