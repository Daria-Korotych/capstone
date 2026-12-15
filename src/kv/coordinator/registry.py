import time
from collections.abc import Callable
from dataclasses import dataclass
from threading import Lock
from typing import Literal

from kv.coordinator.models import FollowerAck, ReplicaHeartbeat, ReplicaView, ShardView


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
    follower_acks: dict[str, FollowerAck] | None = None
    # False after a restart until this replica reaches the leader's ack: a truncated log
    # would otherwise hide behind a stale-high ack.
    acks_trusted: bool = True
    version: str | None = None


class ReplicaRegistry:
    """Shard -> replicas from heartbeats: liveness, lag, round-robin read set."""

    def __init__(
        self,
        dead_after_s: float,
        max_lag: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._dead_after_s = dead_after_s
        self._max_lag = max_lag
        self._clock = clock
        self._shards: dict[str, dict[str, ReplicaRecord]] = {}
        self._read_counters: dict[str, int] = {}
        self._lock = Lock()  # sync handlers run in a threadpool

    def heartbeat(self, hb: ReplicaHeartbeat) -> tuple[bool, ShardView]:
        """(is_new_replica, shard view). Ring membership is explicit (ADR-0020), not set here."""
        now = self._clock()
        with self._lock:
            replicas = self._shards.setdefault(hb.shard_id, {})
            rec = replicas.get(hb.replica_id)
            is_new = rec is None
            if rec is None:
                replicas[hb.replica_id] = ReplicaRecord(
                    hb.shard_id,
                    hb.replica_id,
                    str(hb.url).rstrip("/"),
                    hb.role,
                    hb.incarnation,
                    hb.last_offset,
                    hb.last_ts,
                    now,
                    follower_acks=hb.follower_acks,
                    version=hb.version,
                )
            else:
                if rec.incarnation != hb.incarnation:
                    rec.restarts += 1
                    rec.incarnation = hb.incarnation
                    rec.acks_trusted = False
                rec.url = str(hb.url).rstrip("/")
                rec.role = hb.role
                rec.last_offset = hb.last_offset
                rec.last_ts = hb.last_ts
                rec.last_seen = now
                rec.follower_acks = hb.follower_acks
                rec.version = hb.version
            return is_new, self._view(hb.shard_id, now)

    def ready(self, shard_id: str, n: int) -> bool:
        """An alive leader and at least n alive replicas: the shard may join the ring."""
        now = self._clock()
        with self._lock:
            replicas = self._shards.get(shard_id, {}).values()
            alive = sum(self._alive(rec, now) for rec in replicas)
            return self._leader(shard_id, now) is not None and alive >= n

    def leader(self, shard_id: str) -> ReplicaRecord | None:
        now = self._clock()
        with self._lock:
            return self._leader(shard_id, now)

    def read_set(self, shard_id: str, r: int) -> list[ReplicaRecord]:
        """The first r replicas of `read_order`.

        With R + W > N freshness comes from quorum intersection, so lag alone never
        shrinks the set below r; the lag filter only bounds staleness for small r.
        """
        return self.read_order(shard_id)[:r]

    def read_order(self, shard_id: str) -> list[ReplicaRecord]:
        """Every alive replica in read priority: non-lagging ones round-robin, then lagging
        ones least-lagging first. Each call advances the shard's round-robin counter."""
        now = self._clock()
        with self._lock:
            alive = sorted(
                (rec for rec in self._shards.get(shard_id, {}).values() if self._alive(rec, now)),
                key=lambda rec: rec.replica_id,
            )
            lags = {rec.replica_id: self._lag(rec, shard_id, now)[0] for rec in alive}
            eligible = [rec for rec in alive if lags[rec.replica_id] <= self._max_lag]
            lagging = sorted(
                (rec for rec in alive if lags[rec.replica_id] > self._max_lag),
                key=lambda rec: (lags[rec.replica_id], rec.replica_id),
            )
            start = self._read_counters.get(shard_id, 0)
            self._read_counters[shard_id] = start + 1
            if eligible:
                start %= len(eligible)
                eligible = eligible[start:] + eligible[:start]
            return eligible + lagging

    def views(self) -> list[ShardView]:
        now = self._clock()
        with self._lock:
            return [self._view(shard_id, now) for shard_id in sorted(self._shards)]

    def remove(self, shard_id: str) -> None:
        with self._lock:
            self._shards.pop(shard_id, None)
            self._read_counters.pop(shard_id, None)

    def _alive(self, rec: ReplicaRecord, now: float) -> bool:
        return now - rec.last_seen <= self._dead_after_s

    def _leader(self, shard_id: str, now: float) -> ReplicaRecord | None:
        return next(
            (
                rec
                for rec in self._shards.get(shard_id, {}).values()
                if rec.role == "leader" and self._alive(rec, now)
            ),
            None,
        )

    def _reference(self, shard_id: str, now: float) -> ReplicaRecord | None:
        """Fallback reference when the leader is dead or sent no acks: max alive offset."""
        alive = [r for r in self._shards.get(shard_id, {}).values() if self._alive(r, now)]
        return max(alive, key=lambda r: r.last_offset, default=None)

    def _lag(self, rec: ReplicaRecord, shard_id: str, now: float) -> tuple[int, float]:
        """(lag_records, lag_seconds) against the leader's own snapshot of follower acks.

        Each heartbeat is taken at a different instant, so comparing them reports healthy
        replicas as lagging under load; the leader's acks share one instant with its offset.
        """
        if rec.role == "leader":
            return 0, 0.0
        leader = self._leader(shard_id, now)
        acked_offset, acked_ts = rec.last_offset, rec.last_ts
        if leader is not None and leader.follower_acks is not None:
            ref = leader
            ack = leader.follower_acks.get(rec.replica_id)
            if ack is not None and not rec.acks_trusted and rec.last_offset >= ack.offset:
                rec.acks_trusted = True
            if ack is not None and rec.acks_trusted and ack.offset > acked_offset:
                acked_offset, acked_ts = ack.offset, ack.ts
        else:
            ref = self._reference(shard_id, now)
        if ref is None or ref.last_offset <= acked_offset:
            return 0, 0.0
        return ref.last_offset - acked_offset, max(0.0, ref.last_ts - acked_ts)

    def _view(self, shard_id: str, now: float) -> ShardView:
        views = []
        for rec in sorted(self._shards.get(shard_id, {}).values(), key=lambda r: r.replica_id):
            lag_records, lag_seconds = self._lag(rec, shard_id, now)
            views.append(
                ReplicaView(
                    replica_id=rec.replica_id,
                    url=rec.url,
                    role=rec.role,
                    alive=self._alive(rec, now),
                    last_offset=rec.last_offset,
                    lag_records=lag_records,
                    lag_seconds=lag_seconds,
                    version=rec.version,
                )
            )
        return ShardView(shard_id=shard_id, replicas=views)
