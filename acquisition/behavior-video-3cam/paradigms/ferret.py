"""Ferret behavior paradigm (Amblyopia - Ferrets). Placeholder seam.

The ferret task is not settled yet, so this ships the same keypress-driven
start/stop as PDCT, with the task name ``ferret`` and whatever reason codes
config.toml `[keymap]` defines. When the task is defined, change the reason
codes in config.toml and, if trials should end on their own (e.g. from pose),
return a different ``TrialStopCondition`` here (invariant 8).
"""

from __future__ import annotations

from capture.trial_state_machine import KeypressStopCondition, TrialStopCondition
from paradigms.paradigm import Paradigm, ReasonCode


class FerretParadigm(Paradigm):
    def __init__(self, keymap: dict[str, str], reason_code_labels: dict[str, str]) -> None:
        self._reason_codes = tuple(
            ReasonCode(key=key, code=code, label=reason_code_labels[code]) for key, code in keymap.items()
        )

    @property
    def name(self) -> str:
        return "ferret"

    @property
    def reason_codes(self) -> tuple[ReasonCode, ...]:
        return self._reason_codes

    def default_stop_condition(self) -> TrialStopCondition:
        return KeypressStopCondition()
