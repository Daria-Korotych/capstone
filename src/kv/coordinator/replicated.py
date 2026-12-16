import asyncio
import logging
from collections.abc import Coroutine, Iterable
from urllib.parse import quote

import httpx
from prometheus_client import Counter

from kv.coordinator.errors import ApiError
from kv.coordinator.registry import ReplicaRecord, ReplicaRegistry
from kv.coordinator.ringstate import RingState
from kv.lww import lww_key
from kv.ring import RING_KEY_SEPARATOR, EmptyRingError
from kv.shard.log import Entry

log = logging.getLogger(__name__)

STATUS_OK = 200
STATUS_CREATED = 201
STATUS_NOT_FOUND = 404
STATUS_NOT_LEADER = 409
STATUS_UNAVAILABLE = 503
ETAG_HEADER = "ETag"
STATUS_ERROR_FLOOR = 400  # any other 4xx/5xx means the internal contract is broken


class Missing:
    """A replica that did not answer, as opposed to answering 404; `reason` is for logs."""

    def __init__(self, reason: str) -> None:
        self.reason = reason


class ReplicatedBackend:
    """Writes go to the shard leader with W; reads ask R replicas and repair stale ones.

    While `previous` is set, a key whose owner changed is read from its previous owner, then from
    its new owner, and the LWW winner answers: either one may hold an older copy or tombstone.
    Both need R answers. Previous goes first: if the migration ends in between, the new owner
    already has the key.
    """

    def __init__(
        self,
        ring: RingState,
        registry: ReplicaRegistry,
        client: httpx.AsyncClient,
        w: int,
        r: int,
        read_fallbacks: Counter | None = None,
    ) -> None:
        self._ring = ring
        self._registry = registry
        self._client = client
        self._w = w
        self._r = r
        self._read_fallbacks = read_fallbacks
        # Strong references: repairs outlive the request and must not be garbage-collected.
        self._repairs: set[asyncio.Task] = set()

    async def put(self, table: str, pk: str, sk: str | None, item: dict) -> tuple[bool, int | None]:
        response = await self._write("PUT", table, pk, sk, json=item)
        return response.status_code == STATUS_CREATED, self._version(response)

    async def delete(self, table: str, pk: str, sk: str | None) -> int | None:
        return self._version(await self._write("DELETE", table, pk, sk))

    async def get(self, table: str, pk: str, sk: str | None) -> tuple[dict, int | None] | None:
        key = self._key(table, pk)
        # Both owners are fixed before the first await: a migration may end during the reads.
        shard, previous = self._owner(key), self._previous_owner(key)
        owners = [shard] if previous in (None, shard) else [previous, shard]
        winner = self._newest([await self._read(owner, table, pk, sk) for owner in owners])
        if winner is None or winner["op"] == "delete":
            return None
        return winner["item"], Entry.from_json(winner).hlc

    async def exists(self, table: str, pk: str, sk: str | None) -> bool:
        return await self.get(table, pk, sk) is not None

    @staticmethod
    def _newest(entries: Iterable[dict | None]) -> dict | None:
        held = (e for e in entries if e is not None)
        return max(held, key=lambda e: lww_key(Entry.from_json(e)), default=None)

    @staticmethod
    def _version(response: httpx.Response) -> int | None:
        etag = response.headers.get(ETAG_HEADER)
        return None if etag is None else int(etag.strip('"'))

    async def drain(self) -> None:
        await asyncio.gather(*self._repairs)

    @staticmethod
    def _key(table: str, pk: str) -> str:
        return f"{table}{RING_KEY_SEPARATOR}{pk}"

    def _owner(self, key: str) -> str:
        try:
            return self._ring.owner(key)
        except EmptyRingError:
            raise ApiError(503, "no_shards") from None

    def _previous_owner(self, key: str) -> str | None:
        try:
            return self._ring.previous_owner(key)
        except EmptyRingError:  # a migration that started from an empty ring
            return None

    @staticmethod
    def _url(replica: ReplicaRecord, table: str, pk: str) -> str:
        return f"{replica.url}/internal/items/{table}/{quote(pk, safe='')}"

    async def _write(self, method: str, table: str, pk: str, sk: str | None, **kwargs):
        shard = self._owner(self._key(table, pk))

        def unavailable(cause: str) -> ApiError:
            return ApiError(503, "leader_unavailable", shard=shard, cause=cause)

        leader = self._registry.leader(shard)
        if leader is None:
            raise unavailable("no alive leader")
        params = {"w": self._w, **({} if sk is None else {"sk": sk})}
        try:
            response = await self._client.request(
                method, self._url(leader, table, pk), params=params, **kwargs
            )
        except httpx.TransportError as exc:  # includes timeouts
            raise unavailable(type(exc).__name__) from None
        upstream = f"upstream {response.status_code} from {leader.replica_id}"
        if response.status_code == STATUS_NOT_LEADER:
            raise unavailable(upstream)
        if response.status_code == STATUS_UNAVAILABLE:
            body = response.json()
            version = {k: v for k, v in body.items() if k == "version"}
            raise ApiError(503, body["error"], cause=f"{upstream} (shard {shard})", **version)
        if response.status_code >= STATUS_ERROR_FLOOR:
            raise ApiError(502, "shard_unavailable", shard=shard, cause=upstream)
        return response

    async def _read(self, shard: str, table: str, pk: str, sk: str | None) -> dict | None:
        """The LWW-winning entry among R answers of `shard` (tombstones included), or None."""

        def no_quorum(cause: str) -> ApiError:
            return ApiError(503, "read_quorum_not_reached", shard=shard, cause=cause)

        candidates = self._registry.read_order(shard)
        if len(candidates) < self._r:
            raise no_quorum(f"{len(candidates)}/{self._r} alive replicas")
        params = {} if sk is None else {"sk": sk}
        answered: list[tuple[ReplicaRecord, dict | None]] = []
        failures: list[str] = []
        batch = candidates[: self._r]
        next_candidate = len(batch)
        while True:
            answers = await asyncio.gather(
                *(self._fetch(self._url(rep, table, pk), params) for rep in batch)
            )
            for rep, answer in zip(batch, answers, strict=True):
                if isinstance(answer, Missing):
                    failures.append(f"{rep.replica_id}: {answer.reason}")
                else:
                    answered.append((rep, answer))
            missing = self._r - len(answered)
            if missing <= 0 or next_candidate >= len(candidates):
                break
            batch = candidates[next_candidate : next_candidate + missing]
            next_candidate += len(batch)
            if self._read_fallbacks is not None:
                self._read_fallbacks.labels(shard).inc(len(batch))
        if len(answered) < self._r:
            raise no_quorum(", ".join(failures))
        winner = self._newest(e for _, e in answered)
        if winner is not None:
            winning_key = lww_key(Entry.from_json(winner))
            for rep, entry in answered:
                if entry is None or lww_key(Entry.from_json(entry)) < winning_key:
                    self._spawn(self._repair(rep, winner))
        return winner

    async def _fetch(self, url: str, params: dict):
        """Entry json, None for 404, Missing for any failure to answer."""
        try:
            response = await self._client.get(url, params=params)
        except httpx.TransportError as exc:
            return Missing(type(exc).__name__)
        if response.status_code == STATUS_NOT_FOUND:
            return None
        if response.status_code == STATUS_OK:
            return response.json()
        return Missing(f"upstream {response.status_code}")

    async def _repair(self, replica: ReplicaRecord, entry: dict) -> None:
        """Best effort: a failed repair is logged; the replica's log catch-up still converges."""
        try:
            response = await self._client.post(f"{replica.url}/internal/repair", json=entry)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            log.warning("read repair of %s failed: %r", replica.replica_id, exc)

    def _spawn(self, coro: Coroutine) -> None:
        task = asyncio.create_task(coro)
        self._repairs.add(task)
        task.add_done_callback(self._repairs.discard)
