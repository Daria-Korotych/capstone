import threading
import time
from collections.abc import Callable

LOGICAL_BITS = 16
LOGICAL_MASK = (1 << LOGICAL_BITS) - 1
MS_PER_NS = 1_000_000


def wall_ms() -> int:
    return time.time_ns() // MS_PER_NS


def physical_ms(hlc: int) -> int:
    return hlc >> LOGICAL_BITS


class HybridClock:
    """Hybrid logical clock packed as `physical_ms << LOGICAL_BITS | logical`; never goes back."""

    def __init__(self, now_ms: Callable[[], int] = wall_ms) -> None:
        self._now_ms = now_ms
        self._last = 0
        self._lock = threading.Lock()

    @property
    def last(self) -> int:
        return self._last

    def tick(self) -> int:
        """A local or send event: the next strictly greater timestamp."""
        with self._lock:
            pt = self._now_ms()
            if pt > physical_ms(self._last):
                self._last = pt << LOGICAL_BITS
            else:
                # Logical overflow carries into the physical part, which keeps the order monotonic.
                self._last += 1
            return self._last

    def observe(self, hlc: int) -> None:
        """A receive event: the local clock never lags behind what was seen."""
        with self._lock:
            self._last = max(self._last, hlc)
