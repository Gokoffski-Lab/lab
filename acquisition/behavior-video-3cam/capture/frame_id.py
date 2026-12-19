"""Extends a camera's wrapping frame counter into a monotonic one.

Basler GigE cameras without extended IDs report a 16-bit ``BlockID`` that
wraps at 65535 (about 18 min at 60 fps). A 3-camera session easily runs longer,
and the sync monitor and sidecars both expect frame IDs that only go up.
"""

from __future__ import annotations


class FrameIdUnwrapper:
    def __init__(self, bits: int | None) -> None:
        """``bits=None`` passes IDs through unchanged (64-bit counters)."""
        self._modulus = (1 << bits) if bits else None
        self._offset = 0
        self._last_raw: int | None = None

    def reset(self) -> None:
        self._offset = 0
        self._last_raw = None

    def unwrap(self, raw: int) -> int:
        raw = int(raw)
        if self._modulus is None:
            return raw
        last = self._last_raw
        # A backwards step of more than half the range is a wrap, not a reorder.
        if last is not None and raw < last and (last - raw) > self._modulus // 2:
            self._offset += self._modulus
        self._last_raw = raw
        return raw + self._offset
