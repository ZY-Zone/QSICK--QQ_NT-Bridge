"""Clock source for protocol-generated timestamps.

The UI realism layer measures the offset between this host and an NTP server.
That offset is applied here to protocol-generated times (login/key-exchange
timestamps, message fallbacks, read reports and similar wire fields).  The
operating-system clock is never changed, and local observability timestamps
continue to use the unmodified system clock.
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable

#: Reject a single correction larger than this.  A login that already works
#: should not need a multi-hour step, and an abnormal reply must not be able to
#: move every subsequent protocol timestamp far into the future or past.
MAX_NTP_OFFSET_SECONDS = 3600.0


class ProtocolClock:
    """Thread-safe wall clock with an optional NTP correction."""

    def __init__(
        self, wall_time: Callable[[], float] | None = None
    ) -> None:
        self._wall_time = wall_time or time.time
        self._offset_seconds = 0.0
        self._synchronized = False
        self._lock = threading.RLock()

    @property
    def offset_ms(self) -> float:
        with self._lock:
            return self._offset_seconds * 1000.0

    @property
    def synchronized(self) -> bool:
        with self._lock:
            return self._synchronized

    def now(self) -> float:
        """Return the calibrated wall-clock time in seconds."""

        with self._lock:
            return float(self._wall_time()) + self._offset_seconds

    def now_int(self) -> int:
        return int(self.now())

    def apply_ntp_offset_ms(self, offset_ms: float) -> float:
        """Apply an NTP server-minus-local offset and return the applied value."""

        value = float(offset_ms)
        if not math.isfinite(value):
            raise ValueError("NTP offset must be finite")
        seconds = value / 1000.0
        if abs(seconds) > MAX_NTP_OFFSET_SECONDS:
            raise ValueError(
                f"NTP offset {seconds:.3f}s exceeds "
                f"the {MAX_NTP_OFFSET_SECONDS:.0f}s safety limit"
            )
        with self._lock:
            self._offset_seconds = seconds
            self._synchronized = True
        return seconds * 1000.0


__all__ = ["MAX_NTP_OFFSET_SECONDS", "ProtocolClock"]
