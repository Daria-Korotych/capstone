import asyncio
import logging
import time
from collections import defaultdict

import httpx

from kv.coordinator.registry import ReplicaRegistry
from kv.coordinator.ringstate import RingState
from kv.obs.metrics import CoordinatorMetrics
from kv.ring import RING_KEY_SEPARATOR
from kv.settings import Settings

log = logging.getLogger(__name__)

RETRY_PAUSE_S = 1.0
STATUS_UNAVAILABLE = 503
DEFAULT_PAGE = 500
DEFAULT_RETRIES = 3
REPLICATE_TIMEOUTS_TO_SETTLE = 2
READ_TIMEOUTS_TO_SETTLE = 2
LEADER_WAIT_S = 30.0
LEADER_POLL_S = 0.5


def settle_seconds(settings: Settings) -> float:
    """Longest a write already routed to the old owner can still be in flight.

    Either it waits for replication (2 x replicate_timeout_s), or it is still inside httpx:
    connect, then the write and the read of the answer (connect + 2 x read_timeout_s).
    """
    return max(
        REPLICATE_TIMEOUTS_TO_SETTLE * settings.replicate_timeout_s,
        settings.connect_timeout_s + READ_TIMEOUTS_TO_SETTLE * settings.read_timeout_s,
    )


class MigrationError(Exception):
    """A shard call that cannot succeed; the migration is marked failed."""


class Retryable(MigrationError):
    """No leader, a transport error or a 503: worth another try after a pause."""


class Migrator:
    """Copies every key whose owner changed from each `previous` shard to its new owner (R2).

    Imports keep the original hlc and LWW decides, so a write or delete made on the new owner
    during the copy wins over the older copy, and a rerun of the same ring copies nothing.
    """

    def __init__(
        self,
        ring: RingState,
        registry: ReplicaRegistry,
        client: httpx.AsyncClient,
        w: int,
        vnodes: int,
        settle_s: float,
        page: int = DEFAULT_PAGE,
        retries: int = DEFAULT_RETRIES,
        metrics: CoordinatorMetrics | None = None,
    ) -> None:
        self.ring = ring
        self.registry = registry
        self.client = client
        self.w = w
        self.vnodes = vnodes
        self.page = page
        self.retries = retries
        self.metrics = metrics
        self.settle_s = settle_s
        self.task: asyncio.Task | None = None
        # Only the startup wait for leaders uses these; swappable in tests.
        self.clock = time.monotonic
        self.sleep = asyncio.sleep

    async def settle(self) -> None:
        """Lets writes already sent to the old owner land before it is read."""
        await asyncio.sleep(self.settle_s)

    @property
    def busy(self) -> bool:
        """Copying or still purging: a purge with the old ring must not overlap a new ring."""
        return self.task is not None and not self.task.done()

    def start(self, resume: bool = False) -> asyncio.Task:
        if not self.busy:
            self.task = asyncio.create_task(self.run(resume))
        return self.task

    async def run(self, resume: bool = False) -> None:
        """`resume`: the coordinator just restarted, so the registry fills from heartbeats."""
        if resume and not await self._await_leaders():
            return
        await self.settle()
        try:
            for source in self.ring.previous or ():
                await self._drain(source)
        except Exception as exc:  # anything left unhandled would leave the ring running forever
            log.warning("migration failed: %r", exc)
            self.ring.fail(str(exc) or repr(exc))
            return
        self.ring.finish()
        await self.purge()

    async def _await_leaders(self) -> bool:
        shards = set(self.ring.shards) | set(self.ring.previous or ())
        deadline = self.clock() + LEADER_WAIT_S
        while missing := sorted(s for s in shards if self.registry.leader(s) is None):
            if self.clock() >= deadline:
                self.ring.fail(f"no alive leader for {', '.join(missing)} after {LEADER_WAIT_S}s")
                return False
            await self.sleep(LEADER_POLL_S)
        return True

    async def _drain(self, source: str) -> None:
        cursor = None
        while True:
            params = {"limit": self.page, **({} if cursor is None else {"after": cursor})}
            body = await self._call(source, "GET", "/internal/scan", params=params)
            moving: dict[str, list[dict]] = defaultdict(list)
            for entry in body["entries"]:
                owner = self.ring.owner(f"{entry['table']}{RING_KEY_SEPARATOR}{entry['pk']}")
                if owner != source:
                    moving[owner].append(entry)
            self.ring.count(total=len(body["entries"]))
            for owner, entries in moving.items():
                result = await self._call(
                    owner,
                    "POST",
                    "/internal/import",
                    params={"w": self.w},
                    json={"entries": entries},
                )
                self.ring.count(copied=result["copied"], skipped=result["skipped"])
                if self.metrics is not None:
                    self.metrics.migration_keys.labels("copied").inc(result["copied"])
                    self.metrics.migration_keys.labels("skipped").inc(result["skipped"])
            cursor = body["next"]
            if cursor is None:
                return

    async def _call(self, shard: str, method: str, path: str, **kwargs) -> dict:
        """The shard leader's JSON answer, retried on Retryable; the last error is raised."""
        for attempt in range(self.retries + 1):
            try:
                return await self._once(shard, method, path, **kwargs)
            except Retryable:
                if attempt == self.retries:
                    raise
                await asyncio.sleep(RETRY_PAUSE_S)
        raise AssertionError("unreachable")

    async def _once(self, shard: str, method: str, path: str, **kwargs) -> dict:
        leader = self.registry.leader(shard)
        if leader is None:
            raise Retryable(f"{shard}: no alive leader")
        try:
            response = await self.client.request(method, leader.url + path, **kwargs)
        except httpx.TransportError as exc:
            raise Retryable(f"{shard} {path}: {type(exc).__name__}") from None
        if response.status_code == STATUS_UNAVAILABLE:
            raise Retryable(f"{shard} {path}: upstream {response.status_code}")
        if response.is_error:
            raise MigrationError(f"{shard} {path}: upstream {response.status_code}")
        return response.json()

    async def purge(self) -> None:
        """Best effort: drops copies the old owners no longer own, so item counts line up."""
        shards = self.ring.shards
        body = {"shards": list(shards), "vnodes": self.vnodes}
        for view in self.registry.views():
            if view.shard_id not in shards:
                continue
            for replica in view.replicas:
                if not replica.alive:
                    continue
                try:
                    response = await self.client.post(f"{replica.url}/internal/purge", json=body)
                    response.raise_for_status()
                except httpx.HTTPError as exc:
                    log.warning("purge of %s failed: %r", replica.replica_id, exc)
