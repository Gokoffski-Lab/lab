"""Maps config.toml `[paradigm] active` to a Paradigm implementation."""

from __future__ import annotations

from paradigms.ferret import FerretParadigm
from paradigms.paradigm import Paradigm
from paradigms.pdct import PDCTParadigm

PARADIGMS = {"ferret": FerretParadigm, "pdct": PDCTParadigm}


def build_paradigm(name: str, keymap: dict[str, str], reason_code_labels: dict[str, str]) -> Paradigm:
    try:
        cls = PARADIGMS[name]
    except KeyError:
        raise ValueError(f"unknown paradigm {name!r}; expected one of {sorted(PARADIGMS)}") from None
    return cls(keymap, reason_code_labels)
