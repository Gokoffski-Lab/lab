"""Per-trial multi-camera files that the shared schema does not cover (yet).

- ``*_video.sync.csv`` (one per trial): one row per trigger index in the
  trial window, and for each view the frame's position in that view's video,
  its hardware timestamp and frame ID. Empty cells mean that camera has no
  frame for that trigger. This is what Anipose / 3D triangulation needs to
  pair frames across views.
- ``camera_stats.csv`` (one per session, rewritten after each trial):
  per-trial, per-camera frame counts and losses. ``trials.csv`` keeps the
  shared schema and holds rig-level totals only.

Both carry a ``#schema_version`` line like the shared sidecars. They are local
to this subproject until a consumer needs them in ``shared/``.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

SYNC_SCHEMA_VERSION = 1
CAMERA_STATS_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class ViewFrame:
    frame_index: int  # position in that view's trial video
    hardware_timestamp_ns: int
    frame_id: int


def write_sync_csv(
    path: Path,
    views: Sequence[str],
    start_index: int,
    stop_index: int,
    frames: Mapping[str, Mapping[int, ViewFrame]],
) -> None:
    """``frames[view][trigger_index]`` -> ViewFrame."""
    fields = ["trigger_index"]
    for v in views:
        fields += [f"{v}_frame_index", f"{v}_hardware_timestamp_ns", f"{v}_frame_id"]
    with Path(path).open("w", newline="", encoding="utf-8") as fh:
        fh.write(f"#schema_version={SYNC_SCHEMA_VERSION}\n")
        writer = csv.writer(fh)
        writer.writerow(fields)
        for idx in range(start_index, stop_index + 1):
            row: list[object] = [idx]
            for v in views:
                vf = frames.get(v, {}).get(idx)
                row += ["", "", ""] if vf is None else [vf.frame_index, vf.hardware_timestamp_ns, vf.frame_id]
            writer.writerow(row)


@dataclass(frozen=True)
class CameraTrialStats:
    trial_number: int
    view: str
    serial: str
    n_frames: int  # frames written to this view's video
    missing_triggers: int  # trigger indices in the window this camera has no frame for
    queue_dropped: int  # frames dropped because the writer queue was full
    codec: str


_STATS_FIELDS = ["trial_number", "view", "serial", "n_frames", "missing_triggers", "queue_dropped", "codec"]


def write_camera_stats_csv(path: Path, stats: Sequence[CameraTrialStats]) -> None:
    with Path(path).open("w", newline="", encoding="utf-8") as fh:
        fh.write(f"#schema_version={CAMERA_STATS_SCHEMA_VERSION}\n")
        writer = csv.DictWriter(fh, fieldnames=_STATS_FIELDS)
        writer.writeheader()
        for s in sorted(stats, key=lambda s: (s.trial_number, s.view)):
            writer.writerow({f: getattr(s, f) for f in _STATS_FIELDS})


def read_camera_stats_csv(path: Path) -> list[CameraTrialStats]:
    with Path(path).open("r", newline="", encoding="utf-8") as fh:
        first = fh.readline().strip()
        if first != f"#schema_version={CAMERA_STATS_SCHEMA_VERSION}":
            raise ValueError(f"{path}: unexpected schema line {first!r}")
        rows = list(csv.DictReader(fh))
    return [
        CameraTrialStats(
            trial_number=int(r["trial_number"]),
            view=r["view"],
            serial=r["serial"],
            n_frames=int(r["n_frames"]),
            missing_triggers=int(r["missing_triggers"]),
            queue_dropped=int(r["queue_dropped"]),
            codec=r["codec"],
        )
        for r in rows
    ]
