import asyncio
import base64
import binascii
import json
import logging
import uuid
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Annotated, Literal

import httpx
from fastapi import Body, FastAPI, Query, Response
from fastapi.responses import JSONResponse
from prometheus_client import CollectorRegistry
from pydantic import BaseModel, Field

from kv.http import internal_client
from kv.obs.logs import install_trace_middleware
from kv.obs.metrics import ReplicaMetrics, metrics_response
from kv.ring import RING_KEY_SEPARATOR, HashRing
from kv.settings import Settings
from kv.shard.follower import follower_tick
from kv.shard.heartbeat import heartbeat_loop
from kv.shard.leader import Replicator, recover
from kv.shard.log import Entry, LogGapError, ReplicationLog
from kv.shard.membership import Membership
from kv.shard.replica import QuorumNotReached, Replica
from kv.storage import VersionedStore

log = logging.getLogger(__name__)

ITEM_PATH = "/internal/items/{table}/{pk:path}"
LOG_FILE = "log.jsonl"
DEFAULT_LOG_LIMIT = 1000
DEFAULT_SCAN_LIMIT = 500
CURSOR_FIELDS = ("table", "pk", "sk")
BAD_REQUEST = 400
OK = 200
CREATED = 201
NO_CONTENT = 204
CONFLICT = 409
UNAVAILABLE = 503


class EntryBody(BaseModel):
    offset: int
    op: Literal["put", "delete"]
    table: str
    pk: str
    sk: str | None = None
    item: dict | None = None
    ts: float
    hlc: int
    replica_id: str

    def to_entry(self) -> Entry:
        return Entry(
            self.offset,
            self.op,
            self.table,
            self.pk,
            self.sk,
            self.item,
            self.ts,
            self.hlc,
            self.replica_id,
        )


class ReplicateBody(BaseModel):
    entries: list[EntryBody]


class PurgeBody(BaseModel):
    shards: list[str]
    vnodes: int = Field(ge=1)


def encode_cursor(entry: Entry) -> str:
    raw = json.dumps([entry.table, entry.pk, entry.sk]).encode()
    return base64.urlsafe_b64encode(raw).decode()


def decode_cursor(cursor: str) -> tuple[str, str, str | None]:
    """Raises ValueError on anything that is not an encoded [table, pk, sk]."""
    try:
        key = json.loads(base64.urlsafe_b64decode(cursor))
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(cursor) from exc
    if not (
        isinstance(key, list)
        and len(key) == len(CURSOR_FIELDS)
        and isinstance(key[0], str)
        and isinstance(key[1], str)
        and isinstance(key[2], str | None)
    ):
        raise ValueError(cursor)
    table, pk, sk = key
    return table, pk, sk


def create_shard_app(settings: Settings, client: httpx.AsyncClient | None = None) -> FastAPI:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    store = VersionedStore()
    metrics_registry = CollectorRegistry()
    metrics = ReplicaMetrics(metrics_registry, settings.shard_id or "", settings.replica_id or "")
    metrics.track_items(store)
    replica = Replica(
        settings,
        ReplicationLog(settings.data_dir / LOG_FILE, settings.log_fsync),
        store,
        metrics=metrics,
    )
    replica.load()
    membership = Membership()
    incarnation = uuid.uuid4().hex

    if client is not None:
        replica.replicator = Replicator(client, replica.log, membership, settings.replica_id)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        # An injected client means a test drives the app; no background loops.
        if client is not None:
            try:
                yield
            finally:
                await replica.replicator.close()
            return
        async with internal_client(settings) as own_client:
            replica.replicator = Replicator(
                own_client, replica.log, membership, settings.replica_id
            )

            async def follower_on_tick() -> None:
                await follower_tick(own_client, settings, replica, membership)

            async def leader_on_tick() -> None:
                if not replica.ready:
                    await recover(own_client, replica, membership, settings.n)

            on_tick = leader_on_tick if settings.replica_role == "leader" else follower_on_tick
            heartbeat = None
            if (
                settings.coordinator_url
                and settings.shard_id
                and settings.replica_id
                and settings.advertise_url
            ):
                heartbeat = asyncio.create_task(
                    heartbeat_loop(own_client, settings, replica, membership, incarnation, on_tick)
                )
            try:
                yield
            finally:
                if heartbeat is not None:
                    heartbeat.cancel()
                    await asyncio.gather(heartbeat, return_exceptions=True)
                await replica.replicator.close()

    app = FastAPI(lifespan=lifespan)
    install_trace_middleware(
        app, __name__, {"shard": settings.shard_id, "replica": settings.replica_id}
    )
    app.state.replica = replica
    app.state.metrics_registry = metrics_registry
    app.state.membership = membership
    app.state.incarnation = incarnation

    # An empty ?sk= is the same as no sk.
    @app.get(ITEM_PATH)
    async def get_item(table: str, pk: str, sk: str | None = None):
        replica.reads += 1
        metrics.reads.inc()
        entry = replica.store.get(table, pk, sk or None)
        if entry is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        return entry.to_json()

    def recovering() -> JSONResponse | None:
        if not replica.ready:
            return JSONResponse({"error": "leader_recovering"}, status_code=UNAVAILABLE)
        return None

    def not_writable() -> JSONResponse | None:
        if settings.replica_role != "leader":
            return JSONResponse({"error": "not_leader"}, status_code=CONFLICT)
        return recovering()

    async def write(op, table: str, pk: str, sk: str | None, item: dict | None, w: int):
        """Returns (entry, is_new) or the error response to send instead."""
        if refusal := not_writable():
            return refusal
        try:
            return await replica.write(op, table, pk, sk or None, item, w)
        except QuorumNotReached as exc:
            body = {"error": "write_quorum_not_reached", "version": exc.entry.version}
            return JSONResponse(body, status_code=UNAVAILABLE)

    def etag(entry: Entry) -> dict:
        return {"ETag": f'"{entry.version}"'}

    @app.put(ITEM_PATH)
    async def put_item(
        table: str,
        pk: str,
        w: Annotated[int, Query(ge=1)],
        item: Annotated[dict, Body()],
        sk: str | None = None,
    ):
        result = await write("put", table, pk, sk, item, w)
        if isinstance(result, Response):
            return result
        entry, is_new = result
        return JSONResponse(item, status_code=CREATED if is_new else OK, headers=etag(entry))

    @app.delete(ITEM_PATH)
    async def delete_item(
        table: str, pk: str, w: Annotated[int, Query(ge=1)], sk: str | None = None
    ):
        result = await write("delete", table, pk, sk, None, w)
        if isinstance(result, Response):
            return result
        return Response(status_code=NO_CONTENT, headers=etag(result[0]))

    @app.post("/internal/replicate")
    async def replicate(body: ReplicateBody):
        log.info(
            "replicate",
            extra={
                "batch": len(body.entries),
                "shard": settings.shard_id,
                "replica": settings.replica_id,
            },
        )
        try:
            last = replica.apply_entries([e.to_entry() for e in body.entries])
        except LogGapError as gap:
            return JSONResponse({"error": "gap", "last_offset": gap.last_offset}, status_code=409)
        return {"last_offset": last}

    @app.post("/internal/repair")
    async def repair(body: EntryBody):
        return {"applied": replica.repair(body.to_entry())}

    @app.get("/internal/log")
    async def read_log(after: int = 0, limit: int = DEFAULT_LOG_LIMIT):
        if limit < 1:
            return JSONResponse({"error": "bad_limit"}, status_code=BAD_REQUEST)
        return {"entries": [e.to_json() for e in replica.log.read_after(after, limit)]}

    @app.get("/internal/scan")
    async def scan(
        after: str | None = None,
        limit: Annotated[int, Query(ge=1)] = DEFAULT_SCAN_LIMIT,
    ):
        # Before recovery a leader may miss acknowledged writes: a migration would lose them.
        if refusal := recovering():
            return refusal
        try:
            start = decode_cursor(after) if after else None
        except ValueError:
            return JSONResponse({"error": "bad_cursor"}, status_code=BAD_REQUEST)
        page = replica.store.scan(start, limit)
        cursor = encode_cursor(page[-1]) if len(page) == limit else None
        return {"entries": [e.to_json() for e in page], "next": cursor}

    @app.post("/internal/import")
    async def import_entries(body: ReplicateBody, w: Annotated[int, Query(ge=1)]):
        if refusal := not_writable():
            return refusal
        try:
            # An empty sk is no sk, as on the public write path.
            entries = [replace(e.to_entry(), sk=e.sk or None) for e in body.entries]
            copied, skipped = await replica.import_entries(entries, w)
        except QuorumNotReached as exc:
            error = {"error": "write_quorum_not_reached", "version": exc.entry.version}
            return JSONResponse(error, status_code=UNAVAILABLE)
        return {"copied": copied, "skipped": skipped}

    @app.post("/internal/purge")
    async def purge(body: PurgeBody):
        # A ring without this shard would make every local key look foreign.
        if settings.shard_id not in body.shards:
            return JSONResponse({"error": "own_shard_not_in_ring"}, status_code=BAD_REQUEST)
        ring = HashRing(body.vnodes)
        for shard in body.shards:
            ring.add(shard)

        def owned(entry: Entry) -> bool:
            return (
                ring.node_for(f"{entry.table}{RING_KEY_SEPARATOR}{entry.pk}") == settings.shard_id
            )

        return {"dropped": replica.store.drop(owned)}

    @app.get("/version")
    async def version():
        return {"version": settings.version, "built_at": settings.built_at}

    @app.get("/metrics")
    async def prometheus_metrics():
        return metrics_response(metrics_registry)

    @app.get("/health")
    async def health():
        return {
            "status": "ok",
            "role": "shard",
            "replica_role": settings.replica_role,
            "shard_id": settings.shard_id,
            "replica_id": settings.replica_id,
            "items": replica.store.live_count(),
            "last_offset": replica.log.last_offset,
            "reads": replica.reads,
            "ready": replica.ready,
            "version": settings.version,
        }

    return app
