"""Hook for telling other equipment where a trial starts and stops.

The ferret rig will record ephys (NeuroShank / NeuroGrid) alongside video.
How the two get aligned (a TTL out of a camera line, a DAQ, a shared clock)
is not decided yet, so this is a seam only: ``LoggingSyncOutput`` logs each
trial's boundary trigger index and each camera's hardware timestamp there.
Something that drives real hardware implements ``SyncOutput`` and is passed to
``RecordingSessionController``. Exceptions from it are logged and ignored,
because recording integrity does not depend on it (invariant 4).
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import Mapping

logger = logging.getLogger(__name__)


class SyncOutput(ABC):
    @abstractmethod
    def on_trial_start(self, trial_number: int, trigger_index: int, hw_timestamps_ns: Mapping[str, int]) -> None: ...

    @abstractmethod
    def on_trial_stop(self, trial_number: int, trigger_index: int, hw_timestamps_ns: Mapping[str, int]) -> None: ...


class LoggingSyncOutput(SyncOutput):
    def on_trial_start(self, trial_number: int, trigger_index: int, hw_timestamps_ns: Mapping[str, int]) -> None:
        logger.info("trial %d start: trigger %d, hw_ns=%s", trial_number, trigger_index, dict(hw_timestamps_ns))

    def on_trial_stop(self, trial_number: int, trigger_index: int, hw_timestamps_ns: Mapping[str, int]) -> None:
        logger.info("trial %d stop: trigger %d, hw_ns=%s", trial_number, trigger_index, dict(hw_timestamps_ns))
