import time
from collections.abc import Callable
from dataclasses import dataclass
from threading import Lock
from typing import Literal

from kv.coordinator.models import ReplicaHeartbeat, ReplicaView, ShardView
from kv.ring import HashRing


class ShardRegistry:
    """Shard id -> url, plus the ring over ids. Placement depends only on the id."""

    def __init__(self, ring: HashRing) -> None:
        self._ring = ring
        self._urls: dict[str, str] = {}
        self._lock = Lock()  # sync handlers run in a threadpool

    def register(self, shard_id: str, url: str) -> Literal["created", "updated", "unchanged"]:
        with self._lock:
            known = self._urls.get(shard_id)
            if known == url:
                return "unchanged"
            self._urls[shard_id] = url
            self._ring.add(shard_id)
            return "created" if known is None else "updated"

    def remove(self, shard_id: str) -> None:
        with self._lock:
            self._urls.pop(shard_id, None)
            self._ring.remove(shard_id)

    def owner_for_key(self, key: str) -> tuple[str, str]:
        """(shard_id, url) owning key; raises EmptyRingError when no shard is registered."""
        with self._lock:
            shard_id = self._ring.node_for(key)
            return shard_id, self._urls[shard_id]

    def list(self) -> list[tuple[str, str]]:
        with self._lock:
            return sorted(self._urls.items())


@dataclass
class ReplicaRecord:
    shard_id: str
    replica_id: str
    url: str
    role: Literal["leader", "follower"]
    incarnation: str
    last_offset: int
    last_ts: float
    last_seen: float
    restarts: int = 0


class ReplicaRegistry:
    """Shard -> replicas from heartbeats: liveness, lag, round-robin read set."""

    def __init__(
        self,
        ring: HashRing,
        dead_after_s: float,
        max_lag: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ring = ring
        self._dead_after_s = dead_after_s
        self._max_lag = max_lag
        self._clock = clock
        self._shards: dict[str, dict[str, ReplicaRecord]] = {}
        self._read_counters: dict[str, int] = {}
        self._lock = Lock()  # sync handlers run in a threadpool

    def heartbeat(self, hb: ReplicaHeartbeat) -> tuple[bool, ShardView]:
        """(is_new_replica, shard view). The shard joins the ring on its first replica."""
        now = self._clock()
        with self._lock:
            replicas = self._shards.setdefault(hb.shard_id, {})
            rec = replicas.get(hb.replica_id)
            is_new = rec is None
            if rec is None:
                replicas[hb.replica_id] = ReplicaRecord(
                    hb.shard_id,
                    hb.replica_id,
                    str(hb.url),
                    hb.role,
                    hb.incarnation,
                    hb.last_offset,
                    hb.last_ts,
                    now,
                )
                self._ring.add(hb.shard_id)
            else:
                if rec.incarnation != hb.incarnation:
                    rec.restarts += 1
                    rec.incarnation = hb.incarnation
                rec.url = str(hb.url)
                rec.role = hb.role
                rec.last_offset = hb.last_offset
                rec.last_ts = hb.last_ts
                rec.last_seen = now
            return is_new, self._view(hb.shard_id, now)

    def shard_for_key(self, key: str) -> str:
        """Raises EmptyRingError when no shard is registered."""
        with self._lock:
            return self._ring.node_for(key)

    def leader(self, shard_id: str) -> ReplicaRecord | None:
        now = self._clock()
        with self._lock:
            for rec in self._shards.get(shard_id, {}).values():
                if rec.role == "leader" and self._alive(rec, now):
                    return rec
            return None

    def read_set(self, shard_id: str, r: int) -> list[ReplicaRecord]:
        """Up to r alive, non-lagging replicas, rotating the start point per call."""
        now = self._clock()
        with self._lock:
            ref = self._reference(shard_id, now)
            eligible = sorted(
                (
                    rec
                    for rec in self._shards.get(shard_id, {}).values()
                    if self._alive(rec, now)
                    and ref is not None
                    and ref.last_offset - rec.last_offset <= self._max_lag
                ),
                key=lambda rec: rec.replica_id,
            )
            start = self._read_counters.get(shard_id, 0)
            self._read_counters[shard_id] = start + 1
            if not eligible:
                return []
            start %= len(eligible)
            return [eligible[(start + i) % len(eligible)] for i in range(min(r, len(eligible)))]

    def views(self) -> list[ShardView]:
        now = self._clock()
        with self._lock:
            return [self._view(shard_id, now) for shard_id in sorted(self._shards)]

    def remove(self, shard_id: str) -> None:
        with self._lock:
            self._shards.pop(shard_id, None)
            self._read_counters.pop(shard_id, None)
            self._ring.remove(shard_id)

    def _alive(self, rec: ReplicaRecord, now: float) -> bool:
        return now - rec.last_seen <= self._dead_after_s

    def _reference(self, shard_id: str, now: float) -> ReplicaRecord | None:
        alive = [r for r in self._shards.get(shard_id, {}).values() if self._alive(r, now)]
        return max(alive, key=lambda r: r.last_offset, default=None)

    def _view(self, shard_id: str, now: float) -> ShardView:
        ref = self._reference(shard_id, now)
        views = []
        for rec in sorted(self._shards.get(shard_id, {}).values(), key=lambda r: r.replica_id):
            lag_records = lag_seconds = 0
            if ref is not None and ref.last_offset > rec.last_offset:
                lag_records = ref.last_offset - rec.last_offset
                lag_seconds = max(0.0, ref.last_ts - rec.last_ts)
            views.append(
                ReplicaView(
                    replica_id=rec.replica_id,
                    url=rec.url,
                    role=rec.role,
                    alive=self._alive(rec, now),
                    last_offset=rec.last_offset,
                    lag_records=lag_records,
                    lag_seconds=float(lag_seconds),
                )
            )
        return ShardView(shard_id=shard_id, replicas=views)
