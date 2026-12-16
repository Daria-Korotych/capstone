import asyncio
import time
from collections.abc import Sequence
from dataclasses import replace
from typing import Literal

from kv.hlc import HybridClock
from kv.lww import lww_key
from kv.obs.metrics import ReplicaMetrics
from kv.settings import Settings
from kv.shard.log import Entry, LogGapError, ReplicationLog
from kv.storage import VersionedStore


class QuorumNotReached(Exception):
    def __init__(self, entry: Entry):
        super().__init__(f"write quorum not reached for offset {entry.offset}")
        self.entry = entry


class Replica:
    """A shard replica: durable log plus the versioned state built from it."""

    def __init__(
        self,
        settings: Settings,
        log: ReplicationLog,
        store: VersionedStore,
        clock: HybridClock | None = None,
        metrics: ReplicaMetrics | None = None,
    ):
        self.settings = settings
        self.log = log
        self.store = store
        self.clock = clock or HybridClock()
        self.metrics = metrics
        self.reads = 0
        # Leaders become ready after recovery (Task 5); followers have nothing to recover.
        self.ready = settings.replica_role == "follower"
        # A kv.shard.leader.Replicator, set by the app once its HTTP client exists.
        self.replicator = None
        self._write_lock = asyncio.Lock()

    def load(self) -> None:
        for entry in self.log.load():
            self.clock.observe(entry.hlc)
            self.store.apply(entry)

    def apply_entries(self, entries: Sequence[Entry]) -> int:
        """Append and apply in-order entries; already-held offsets are skipped."""
        fresh = [e for e in entries if e.offset > self.log.last_offset]
        if fresh and fresh[0].offset != self.log.last_offset + 1:
            raise LogGapError(self.log.last_offset)
        self.log.append(fresh)
        for entry in fresh:
            self.clock.observe(entry.hlc)
            self.store.apply(entry)
        return self.log.last_offset

    def repair(self, entry: Entry) -> bool:
        """Read repair: update state only; the log stays a pure copy of the leader's."""
        self.clock.observe(entry.hlc)
        return self.store.apply(entry)

    async def write(
        self,
        op: Literal["put", "delete"],
        table: str,
        pk: str,
        sk: str | None,
        item: dict | None,
        w: int,
    ) -> tuple[Entry, bool]:
        """Leader write: the entry is visible locally before the quorum answers (spec R3)."""
        async with self._write_lock:
            prior = self.store.get(table, pk, sk)
            entry = Entry(
                self.log.last_offset + 1,
                op,
                table,
                pk,
                sk,
                item,
                time.time(),
                self.clock.tick(),
                self.settings.replica_id or "",
            )
            self.apply_entries([entry])
        started = time.perf_counter()
        replicated = await self.replicator.replicate(
            entry, w - 1, self.settings.replicate_timeout_s
        )
        if self.metrics:
            self.metrics.replicate_duration.observe(time.perf_counter() - started)
        if not replicated:
            raise QuorumNotReached(entry)
        return entry, prior is None or prior.op == "delete"

    async def import_entries(self, entries: Sequence[Entry], w: int) -> tuple[int, int]:
        """Migration copy: keeps each entry's hlc and replica_id; returns (copied, skipped)."""
        copied = []
        # An equal lww_key is the same write already held from an earlier attempt whose quorum
        # may have failed: it is skipped but still has to reach the quorum before we answer.
        to_confirm = []
        async with self._write_lock:
            for source in entries:
                current = self.store.get(source.table, source.pk, source.sk)
                if current is not None and lww_key(source) <= lww_key(current):
                    if lww_key(source) == lww_key(current):
                        to_confirm.append(current)
                    continue
                entry = replace(source, offset=self.log.last_offset + 1)
                self.apply_entries([entry])
                copied.append(entry)
                to_confirm.append(entry)
        timeout = self.settings.replicate_timeout_s
        results = await asyncio.gather(
            *(self.replicator.replicate(e, w - 1, timeout) for e in to_confirm)
        )
        for entry, replicated in zip(to_confirm, results, strict=True):
            if not replicated:
                raise QuorumNotReached(entry)
        return len(copied), len(entries) - len(copied)
