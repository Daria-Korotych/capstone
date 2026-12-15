import math
from dataclasses import dataclass
from typing import Literal

Action = Literal["scale_up", "scale_down", "rebalance"]


@dataclass(frozen=True)
class Thresholds:
    up_ms: float = 150.0
    up_for_s: float = 120.0
    down_ms: float = 75.0
    down_for_s: float = 600.0
    cooldown_s: float = 300.0
    min_shards: int = 1
    max_shards: int = 2


class Policy:
    """Decides on one observation per tick; a window holds only while its condition holds."""

    def __init__(self, t: Thresholds) -> None:
        self.t = t
        self._high_since: float | None = None
        self._low_since: float | None = None
        self._cooldown_until = -math.inf
        self._shards: int | None = None

    def decide(
        self, now: float, p99_ms: float | None, shards: int, migrating: bool
    ) -> Action | None:
        t = self.t
        # A window measures the current topology only: a shard change (manual --do too) restarts it.
        if self._shards is not None and shards != self._shards:
            self.reset()
            self.done(now)
        self._shards = shards
        if migrating:
            self.reset()
            return None
        high = p99_ms is not None and p99_ms > t.up_ms
        low = p99_ms is None or p99_ms < t.down_ms  # no traffic means spare shards
        self._high_since = (now if self._high_since is None else self._high_since) if high else None
        self._low_since = (now if self._low_since is None else self._low_since) if low else None
        if now < self._cooldown_until:
            return None
        if high and shards < t.max_shards and now - self._high_since >= t.up_for_s:
            return "scale_up"
        if low and shards > t.min_shards and now - self._low_since >= t.down_for_s:
            return "scale_down"
        return None

    def done(self, now: float) -> None:
        self._cooldown_until = now + self.t.cooldown_s

    def reset(self) -> None:
        """Forget both windows, e.g. after a tick with no observation."""
        self._high_since = self._low_since = None
