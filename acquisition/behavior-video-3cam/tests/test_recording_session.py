"""RecordingSessionController on a 3-camera hardware-triggered mock rig:
trial lifecycle, common start/stop window across views, per-view files,
sync table, per-camera stats, flag targeting. No Qt (invariant 4)."""

from __future__ import annotations

import csv
import time

from behavior_schema.timestamps import read_timestamps_csv
from capture.trial_state_machine import TrialPhase, TrialToggleAction
from app.config import TrialTimingConfig
from labnaming import parse_filename
from storage.sync_files import read_camera_stats_csv

from helpers import VIEWS, make_config, make_session, teardown, wait_until


def _record_one_trial(controller, rig, seconds=0.4):
    assert wait_until(lambda: all(c.controller.frames_received > 5 for c in rig.cameras))
    assert controller.toggle_trial() is TrialToggleAction.STARTED
    time.sleep(seconds)
    assert controller.toggle_trial() is TrialToggleAction.STOPPED


def _read_sync(path):
    with path.open(encoding="utf-8") as fh:
        assert fh.readline().startswith("#schema_version=")
        return list(csv.DictReader(fh))


def test_full_trial_writes_one_video_and_sidecar_per_view_plus_sync_table(tmp_path):
    controller, rig, clock = make_session(tmp_path)
    try:
        _record_one_trial(controller, rig)
        assert controller.phase is TrialPhase.IDLE

        videos = sorted(tmp_path.glob("*.mp4"))
        assert [parse_filename(p.name)["stim"] for p in videos] == sorted(VIEWS)
        for p in videos:
            fields = parse_filename(p.name)
            assert (fields["sub"], fields["ses"], fields["run"], fields["modality"]) == ("F000", "20261213", 1, "video")
            assert p.stat().st_size > 0
        assert len(list(tmp_path.glob("*_video.timestamps.csv"))) == 3
        assert (tmp_path / "sub-F000_ses-20261213_run-01_video.sync.csv").exists()
        assert (tmp_path / "trials.csv").exists()
        assert (tmp_path / "camera_stats.csv").exists()
    finally:
        teardown(rig, clock)


def test_all_views_cover_the_same_trigger_window(tmp_path):
    controller, rig, clock = make_session(tmp_path)
    try:
        _record_one_trial(controller, rig)
        rows = _read_sync(tmp_path / "sub-F000_ses-20261213_run-01_video.sync.csv")
        assert rows
        # Every trigger in the window has a frame from every camera...
        for row in rows:
            for v in VIEWS:
                assert row[f"{v}_frame_index"] != "", (row["trigger_index"], v)
        # ...and the same frame position in each video.
        for row in rows:
            assert len({row[f"{v}_frame_index"] for v in VIEWS}) == 1

        counts = []
        for v in VIEWS:
            _, ts = read_timestamps_csv(tmp_path / f"sub-F000_ses-20261213_stim-{v}_run-01_video.timestamps.csv")
            counts.append(len(ts))
        assert len(set(counts)) == 1
        assert counts[0] == len(rows)

        record = controller.trial_records()[0]
        assert record.n_frames == len(rows)
        assert record.dropped_frames == 0
    finally:
        teardown(rig, clock)


def test_preroll_is_trimmed_to_a_common_start(tmp_path):
    # Cameras with different clock offsets and drift still start on one trigger.
    controller, rig, clock = make_session(tmp_path)
    try:
        assert wait_until(lambda: all(c.controller.frames_received > 10 for c in rig.cameras))
        controller.toggle_trial()
        time.sleep(0.3)
        controller.toggle_trial()
        rows = _read_sync(tmp_path / "sub-F000_ses-20261213_run-01_video.sync.csv")
        first = rows[0]
        assert all(first[f"{v}_frame_index"] == "0" for v in VIEWS)
    finally:
        teardown(rig, clock)


def test_missed_triggers_on_one_camera_are_counted_and_left_blank(tmp_path):
    controller, rig, clock = make_session(tmp_path, camera_kwargs={"left": {"drop_triggers": set(range(30, 34))}})
    try:
        assert wait_until(lambda: all(c.controller.frames_received > 3 for c in rig.cameras))
        controller.toggle_trial()
        time.sleep(0.8)
        controller.toggle_trial()
        stats = {s.view: s for s in read_camera_stats_csv(tmp_path / "camera_stats.csv")}
        assert stats["left"].missing_triggers == 4
        assert stats["top"].missing_triggers == 0
        assert stats["left"].n_frames == stats["top"].n_frames - 4
        rows = _read_sync(tmp_path / "sub-F000_ses-20261213_run-01_video.sync.csv")
        assert sum(1 for r in rows if r["left_frame_index"] == "") == 4

        record = controller.trial_records()[0]
        assert record.n_frames == len(rows) - 4  # only complete sets
        assert record.dropped_frames == 4
    finally:
        teardown(rig, clock)


def test_min_duration_swallow_leaves_trial_recording(tmp_path):
    controller, rig, clock = make_session(tmp_path)
    try:
        controller.toggle_trial()
        assert controller.toggle_trial() is TrialToggleAction.SWALLOWED_MIN_DURATION
        assert controller.phase is TrialPhase.RECORDING
    finally:
        time.sleep(0.1)
        controller.toggle_trial()
        teardown(rig, clock)


def test_trial_limit_refuses_new_trial(tmp_path):
    config = make_config(tmp_path)
    from dataclasses import replace

    config = replace(config, storage=replace(config.storage, max_trials_per_session=1))
    controller, rig, clock = make_session(tmp_path, config=config)
    try:
        _record_one_trial(controller, rig, seconds=0.1)
        assert controller.toggle_trial() is TrialToggleAction.REFUSED_MAX_TRIALS
        assert controller.phase is TrialPhase.IDLE
    finally:
        teardown(rig, clock)


def test_flag_targets_current_then_last_completed_trial(tmp_path):
    controller, rig, clock = make_session(tmp_path)
    try:
        controller.toggle_trial()
        controller.toggle_flag("out_of_view")
        assert controller.active_flags(1) == frozenset({"out_of_view"})
        time.sleep(0.3)
        controller.toggle_trial()
        assert controller.trial_records()[0].flags == frozenset({"out_of_view"})

        controller.toggle_flag("experimenter_error")  # targets completed trial 1
        assert controller.trial_records()[0].flags == frozenset({"out_of_view", "experimenter_error"})
        assert "experimenter_error" in (tmp_path / "trials.csv").read_text(encoding="utf-8")

        controller.toggle_flag("experimenter_error")  # toggle, not set
        assert controller.trial_records()[0].flags == frozenset({"out_of_view"})
    finally:
        teardown(rig, clock)


def test_discard_last_removes_every_views_files(tmp_path):
    controller, rig, clock = make_session(tmp_path)
    try:
        _record_one_trial(controller, rig, seconds=0.3)
        assert len(list(tmp_path.glob("*.mp4"))) == 3
        assert controller.discard_last() == 1
        assert controller.trial_records() == []
        assert controller.camera_stats() == []
        assert controller.current_trial_number == 0
        assert list(tmp_path.glob("*.mp4")) == []
        assert list(tmp_path.glob("*timestamps.csv")) == []
        assert list(tmp_path.glob("*sync.csv")) == []
        assert controller.discard_last() is None
    finally:
        teardown(rig, clock)


def test_max_duration_auto_stop_via_tick(tmp_path):
    timing = TrialTimingConfig(min_trial_duration_s=0.05, suspicious_duration_s=0.1, max_trial_duration_s=0.2)
    controller, rig, clock = make_session(tmp_path, config=make_config(tmp_path, timing=timing))
    try:
        controller.toggle_trial()
        time.sleep(0.3)
        controller.tick()
        assert controller.phase is TrialPhase.IDLE
        assert "max_duration_reached" in controller.trial_records()[0].auto_flags
        assert len(list(tmp_path.glob("*.mp4"))) == 3
    finally:
        teardown(rig, clock)


def test_per_camera_drop_counts_are_reported(tmp_path):
    controller, rig, clock = make_session(tmp_path)
    try:
        assert controller.per_camera_dropped() == {v: 0 for v in VIEWS}
        _record_one_trial(controller, rig, seconds=0.2)
        drops = controller.per_camera_dropped()
        assert set(drops) == set(VIEWS)
        assert controller.dropped_frame_count == sum(drops.values())
    finally:
        teardown(rig, clock)


def test_two_trials_get_run_01_and_run_02(tmp_path):
    controller, rig, clock = make_session(tmp_path)
    try:
        _record_one_trial(controller, rig, seconds=0.2)
        _record_one_trial(controller, rig, seconds=0.2)
        runs = sorted({parse_filename(p.name)["run"] for p in tmp_path.glob("*.mp4")})
        assert runs == [1, 2]
        stats = read_camera_stats_csv(tmp_path / "camera_stats.csv")
        assert sorted({(s.trial_number, s.view) for s in stats}) == sorted((t, v) for t in (1, 2) for v in VIEWS)
    finally:
        teardown(rig, clock)


def test_queue_drops_are_not_also_counted_as_missing_triggers(tmp_path, monkeypatch):
    import capture.recording_session as rs
    from capture.frame_queue import BoundedFrameQueue

    class EveryThirdDropped(BoundedFrameQueue):
        def __init__(self, maxsize):
            super().__init__(maxsize)
            self._n = 0

        def put_or_drop(self, frame):
            self._n += 1
            if self._n % 3 == 0:
                with self._lock:
                    self._dropped_count += 1
                return False
            return super().put_or_drop(frame)

    monkeypatch.setattr(rs, "BoundedFrameQueue", EveryThirdDropped)
    controller, rig, clock = make_session(tmp_path)
    try:
        _record_one_trial(controller, rig)
        stats = read_camera_stats_csv(tmp_path / "camera_stats.csv")
        assert all(s.queue_dropped > 0 for s in stats)
        assert all(s.missing_triggers == 0 for s in stats), stats
        (record,) = controller.trial_records()
        assert record.dropped_frames == sum(s.queue_dropped for s in stats)
    finally:
        teardown(rig, clock)


def test_achieved_fps_leaves_out_preroll_frames(tmp_path):
    from dataclasses import replace

    config = make_config(tmp_path)
    config = replace(config, capture=replace(config.capture, preroll_buffer_s=0.5))  # 30 frames at 60 fps
    controller, rig, clock = make_session(tmp_path, config=config)
    try:
        assert wait_until(lambda: all(c.controller.frames_received > 40 for c in rig.cameras))
        _record_one_trial(controller, rig, seconds=0.5)
        (record,) = controller.trial_records()
        # Counting the 30 pre-roll frames would report ~120 fps.
        assert 40 < record.achieved_fps < 80, record.achieved_fps
    finally:
        teardown(rig, clock)


def test_writer_refuses_frames_of_the_wrong_size(tmp_path):
    import numpy as np
    import pytest

    from capture.frame import Frame
    from capture.frame_queue import BoundedFrameQueue
    from capture.writer import WriterError, WriterThread

    q = BoundedFrameQueue(maxsize=4)
    writer = WriterThread(
        frame_queue=q, output_path=tmp_path / "x.mp4", width=16, height=16, fps=60,
        codec="libx264", crf=28, pixel_format="yuv420p",
        preroll_frames=[Frame(np.zeros((24, 16), dtype=np.uint8), 0, 0, 0)],
    )
    writer.start()
    writer.stop()
    writer.join(timeout=30)
    with pytest.raises(WriterError, match="16x24"):
        writer.raise_if_failed()
    assert writer.frames_written == 0
