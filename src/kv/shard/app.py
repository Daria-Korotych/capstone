import asyncio
import uuid
from contextlib import asynccontextmanager
from typing import Literal

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from kv.settings import Settings
from kv.shard.follower import follower_tick
from kv.shard.heartbeat import heartbeat_loop
from kv.shard.log import Entry, LogGapError, ReplicationLog
from kv.shard.membership import Membership
from kv.shard.replica import Replica
from kv.storage import VersionedStore

ITEM_PATH = "/internal/items/{table}/{pk:path}"
LOG_FILE = "log.jsonl"
DEFAULT_LOG_LIMIT = 1000
BAD_REQUEST = 400


class EntryBody(BaseModel):
    offset: int
    op: Literal["put", "delete"]
    table: str
    pk: str
    sk: str | None = None
    item: dict | None = None
    ts: float

    def to_entry(self) -> Entry:
        return Entry(self.offset, self.op, self.table, self.pk, self.sk, self.item, self.ts)


class ReplicateBody(BaseModel):
    entries: list[EntryBody]


def create_shard_app(settings: Settings, client: httpx.AsyncClient | None = None) -> FastAPI:
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    replica = Replica(
        settings,
        ReplicationLog(settings.data_dir / LOG_FILE, settings.log_fsync),
        VersionedStore(),
    )
    replica.load()
    membership = Membership()
    incarnation = uuid.uuid4().hex

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        # An injected client means a test drives the app; no background loops.
        if client is not None or not (
            settings.coordinator_url
            and settings.shard_id
            and settings.replica_id
            and settings.advertise_url
        ):
            yield
            return
        timeout = httpx.Timeout(settings.read_timeout_s, connect=settings.connect_timeout_s)
        async with httpx.AsyncClient(timeout=timeout) as own_client:

            async def follower_on_tick() -> None:
                await follower_tick(own_client, settings, replica, membership)

            async def leader_on_tick() -> None:
                """Placeholder; Task 5 replaces it with leader recovery."""

            on_tick = leader_on_tick if settings.replica_role == "leader" else follower_on_tick
            task = asyncio.create_task(
                heartbeat_loop(own_client, settings, replica, membership, incarnation, on_tick)
            )
            try:
                yield
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    app = FastAPI(lifespan=lifespan)
    app.state.replica = replica
    app.state.membership = membership

    # An empty ?sk= is the same as no sk.
    @app.get(ITEM_PATH)
    async def get_item(table: str, pk: str, sk: str | None = None):
        replica.reads += 1
        entry = replica.store.get(table, pk, sk or None)
        if entry is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        return entry.to_json()

    @app.post("/internal/replicate")
    async def replicate(body: ReplicateBody):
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
        }

    return app
