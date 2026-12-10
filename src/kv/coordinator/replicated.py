import asyncio
import logging
from collections.abc import Coroutine
from urllib.parse import quote

import httpx

from kv.coordinator.errors import ApiError
from kv.coordinator.registry import ReplicaRecord, ReplicaRegistry
from kv.ring import EmptyRingError

log = logging.getLogger(__name__)

RING_KEY_SEPARATOR = (
    "\x1f"  # ADR-0007: ring key is table + separator + pk; the sort key is not hashed
)
STATUS_OK = 200
STATUS_CREATED = 201
STATUS_NOT_FOUND = 404
STATUS_NOT_LEADER = 409
STATUS_UNAVAILABLE = 503
STATUS_ERROR_FLOOR = 400  # any other 4xx/5xx means the internal contract is broken
MISSING = object()  # a replica that did not answer, as opposed to answering 404


class ReplicatedBackend:
    """Writes go to the shard leader with W; reads ask R replicas and repair stale ones."""

    def __init__(
        self, registry: ReplicaRegistry, client: httpx.AsyncClient, w: int, r: int
    ) -> None:
        self._registry = registry
        self._client = client
        self._w = w
        self._r = r
        # Strong references: repairs outlive the request and must not be garbage-collected.
        self._repairs: set[asyncio.Task] = set()

    async def put(self, table: str, pk: str, sk: str | None, item: dict) -> bool:
        return (await self._write("PUT", table, pk, sk, json=item)).status_code == STATUS_CREATED

    async def delete(self, table: str, pk: str, sk: str | None) -> None:
        await self._write("DELETE", table, pk, sk)

    async def get(self, table: str, pk: str, sk: str | None) -> dict | None:
        winner = await self._read(table, pk, sk)
        return None if winner is None or winner["op"] == "delete" else winner["item"]

    async def exists(self, table: str, pk: str, sk: str | None) -> bool:
        return await self.get(table, pk, sk) is not None

    async def drain(self) -> None:
        await asyncio.gather(*self._repairs)

    def _shard(self, table: str, pk: str) -> str:
        try:
            return self._registry.shard_for_key(f"{table}{RING_KEY_SEPARATOR}{pk}")
        except EmptyRingError:
            raise ApiError(503, "no_shards") from None

    @staticmethod
    def _url(replica: ReplicaRecord, table: str, pk: str) -> str:
        return f"{replica.url}/internal/items/{table}/{quote(pk, safe='')}"

    async def _write(self, method: str, table: str, pk: str, sk: str | None, **kwargs):
        shard = self._shard(table, pk)
        unavailable = ApiError(503, "leader_unavailable", shard=shard)
        leader = self._registry.leader(shard)
        if leader is None:
            raise unavailable
        params = {"w": self._w, **({} if sk is None else {"sk": sk})}
        try:
            response = await self._client.request(
                method, self._url(leader, table, pk), params=params, **kwargs
            )
        except httpx.TransportError:  # includes timeouts
            raise unavailable from None
        if response.status_code == STATUS_NOT_LEADER:
            raise unavailable
        if response.status_code == STATUS_UNAVAILABLE:
            body = response.json()
            raise ApiError(503, body["error"], **{k: v for k, v in body.items() if k == "version"})
        if response.status_code >= STATUS_ERROR_FLOOR:
            raise ApiError(502, "shard_unavailable", shard=shard)
        return response

    async def _read(self, table: str, pk: str, sk: str | None) -> dict | None:
        """The highest-version entry among R answers (tombstones included), or None."""
        shard = self._shard(table, pk)
        no_quorum = ApiError(503, "read_quorum_not_reached", shard=shard)
        replicas = self._registry.read_set(shard, self._r)
        if len(replicas) < self._r:
            raise no_quorum
        params = {} if sk is None else {"sk": sk}
        answers = await asyncio.gather(
            *(self._fetch(self._url(rep, table, pk), params) for rep in replicas)
        )
        answered = [(rep, e) for rep, e in zip(replicas, answers, strict=True) if e is not MISSING]
        if len(answered) < self._r:
            raise no_quorum
        winner = max(
            (e for _, e in answered if e is not None), key=lambda e: e["version"], default=None
        )
        if winner is not None:
            for rep, entry in answered:
                if (0 if entry is None else entry["version"]) < winner["version"]:
                    self._spawn(self._repair(rep, winner))
        return winner

    async def _fetch(self, url: str, params: dict):
        """Entry json, None for 404, MISSING for any failure to answer."""
        try:
            response = await self._client.get(url, params=params)
        except httpx.TransportError:
            return MISSING
        if response.status_code == STATUS_NOT_FOUND:
            return None
        return response.json() if response.status_code == STATUS_OK else MISSING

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
