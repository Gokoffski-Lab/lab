"""The unit of data a CameraBackend produces per exposure."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

UNINDEXED = -1


@dataclass(frozen=True)
class Frame:
    """One captured image plus its camera-supplied chunk data.

    ``hardware_timestamp_ns`` and ``frame_id`` come from the camera's onboard
    chunk data, never host wall-clock arrival time (CLAUDE.md
    invariant 6).

    ``trigger_index`` says which trigger pulse of the rig produced this frame,
    so frames from different cameras can be matched (CLAUDE.md "Multi-camera
    sync"). Backends leave it at ``UNINDEXED``; ``CaptureController`` assigns it
    through the rig's ``TriggerIndexer`` before the frame reaches the
    pre-roll buffer, the writer or the sync monitor.
    """

    image: np.ndarray
    hardware_timestamp_ns: int
    frame_id: int
    trigger_index: int = UNINDEXED
