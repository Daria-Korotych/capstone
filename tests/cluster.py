import asyncio
import sys
import time
from collections.abc import Iterable
from urllib.parse import quote

import httpx
from fastapi import FastAPI
from prometheus_client.parser import text_string_to_metric_families

from kv.coordinator.app import create_coordinator_app
from kv.coordinator.registry import ReplicaRegistry
from kv.http import propagate_trace
from kv.ring import RING_KEY_SEPARATOR
from kv.settings import DEFAULT_DEAD_AFTER_S, DEFAULT_MAX_LAG, Settings
from kv.shard.app import create_shard_app
from kv.shard.follower import follower_tick
from kv.shard.heartbeat import heartbeat_body
from kv.shard.leader import recover
from kv.shard.membership import ReplicaInfo

COORD_HOST = "coord:9000"
COORD_URL = f"http://{COORD_HOST}"
SHARD_IDS = ("shard-1", "shard-2")
REPLICA_SUFFIXES = ("r1", "r2", "r3")
LEADER_SUFFIX = "r1"
REPLICA_PORT = 8081
N = 3
CATALOG_FILE = "c.json"
RING_FILE = "ring.json"
# Stopped replicas refuse at once, so no test waits this long; a CI runner can stall past 0.2 s.
REPLICATE_TIMEOUT_S = 2.0
TABLE = "users"
USERS = {"name": TABLE, "partition_key": "user_id"}
EVENTS_TABLE = "events"
EVENTS = {"name": EVENTS_TABLE, "partition_key": "user_id", "sort_key": "ts"}
CREATED, OK = 201, 200
PK = "u1"
ITEM_V1 = {"name": "v1"}
ITEM_V2 = {"name": "v2"}
POLL_DEADLINE_S = 5.0
POLL_STEP_S = 0.01
# The migrator's settle pause derives from these timeouts; tests hold it explicitly instead.
NO_SETTLE = {"replicate_timeout_s": 0.0, "connect_timeout_s": 0.0, "read_timeout_s": 0.0}


def asgi_router(apps: dict[str, FastAPI], down: set[str] | None = None) -> httpx.AsyncClient:
    """One client that dispatches by `host:port` to the matching in-process ASGI app.

    `apps` is read per request, so apps may be added or replaced later; hosts in `down` refuse.
    """
    down = set() if down is None else down

    async def route(request: httpx.Request) -> httpx.Response:
        host = f"{request.url.host}:{request.url.port}"
        if host in down:
            raise httpx.ConnectError("connection refused", request=request)
        return await httpx.ASGITransport(app=apps[host]).handle_async_request(request)

    return httpx.AsyncClient(
        transport=httpx.MockTransport(route), event_hooks={"request": [propagate_trace]}
    )


async def heartbeat_round(
    http: httpx.AsyncClient, coordinator_url: str, replicas: Iterable[FastAPI]
) -> None:
    """One heartbeat tick per replica: register all, then each learns its full replica set
    and runs its role's tick (follower catch-up, or recovery for a not-ready leader)."""
    replicas = list(replicas)
    for app in replicas:
        replica = app.state.replica
        body = heartbeat_body(replica.settings, replica, app.state.incarnation)
        (await http.post(f"{coordinator_url}/shards", json=body)).raise_for_status()
    views = {v["shard_id"]: v for v in (await http.get(f"{coordinator_url}/shards")).json()}
    for app in replicas:
        replica, membership = app.state.replica, app.state.membership
        settings = replica.settings
        membership.update([ReplicaInfo.from_json(r) for r in views[settings.shard_id]["replicas"]])
        if settings.replica_role == "follower":
            await follower_tick(http, settings, replica, membership)
        elif not replica.ready:
            await recover(http, replica, membership, settings.n)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def replica_id(shard_id: str, suffix: str) -> str:
    return f"{shard_id}-{suffix}"


def host_of(rid: str) -> str:
    return f"{rid}:{REPLICA_PORT}"


class Cluster:
    """Coordinator + 2 shards x 3 replicas in-process; heartbeats are driven by `tick`."""

    def __init__(self, tmp_path):
        self.tmp_path = tmp_path
        self.apps = {}
        self.down = set()
        self.http = asgi_router(self.apps, self.down)
        self.clock = FakeClock()
        self.replicas = {}
        for shard_id in SHARD_IDS:
            for suffix in REPLICA_SUFFIXES:
                self.start_replica(shard_id, suffix)
        self.coordinator = None

    def start_replica(self, shard_id: str, suffix: str, **overrides):
        rid = replica_id(shard_id, suffix)
        settings = Settings(
            role="shard",
            shard_id=shard_id,
            replica_id=rid,
            replica_role="leader" if suffix == LEADER_SUFFIX else "follower",
            advertise_url=f"http://{host_of(rid)}",
            data_dir=self.tmp_path / rid,
            replicate_timeout_s=REPLICATE_TIMEOUT_S,
            n=N,
            **overrides,
        )
        app = create_shard_app(settings, client=self.http)
        self.apps[host_of(rid)] = self.replicas[rid] = app
        self.down.discard(host_of(rid))
        return app

    def stop(self, rid: str) -> None:
        self.down.add(host_of(rid))

    def start_coordinator(self, **overrides):
        settings = Settings(
            role="coordinator",
            catalog_path=self.tmp_path / CATALOG_FILE,
            ring_state_path=self.tmp_path / RING_FILE,
            n=N,
            **{"ring_shards": SHARD_IDS, **NO_SETTLE, **overrides},
        )
        registry = ReplicaRegistry(DEFAULT_DEAD_AFTER_S, DEFAULT_MAX_LAG, self.clock)
        self.coordinator = create_coordinator_app(settings, registry=registry, client=self.http)
        self.apps[COORD_HOST] = self.coordinator
        return self.coordinator

    async def tick(self, *rids: str) -> None:
        """Heartbeat from the given replicas, default: every replica not stopped."""
        rids = rids or [r for r in self.replicas if host_of(r) not in self.down]
        await heartbeat_round(self.http, COORD_URL, [self.replicas[r] for r in rids])

    async def drain(self) -> None:
        await self.coordinator.state.backend.drain()

    def store(self, rid: str):
        return self.replicas[rid].state.replica.store

    def owner(self, pk: str, table: str = TABLE) -> str:
        return self.coordinator.state.ring.owner(f"{table}{RING_KEY_SEPARATOR}{pk}")

    @property
    def migrator(self):
        return self.coordinator.state.migrator

    def ring_status(self) -> dict:
        return self.coordinator.state.ring.to_json()["migration"]

    def store_keys(self, rid: str) -> set[str]:
        """Partition keys held by a replica, tombstones included."""
        return {e.pk for e in self.store(rid).scan(None, sys.maxsize)}

    async def close(self) -> None:
        if self.coordinator is not None and self.migrator.task is not None:
            self.migrator.task.cancel()
        for app in self.replicas.values():
            await app.state.replica.replicator.close()
        await self.http.aclose()

    def __getattr__(self, method):
        """cluster.get(path) etc. call the coordinator."""
        if method not in {"get", "put", "head", "delete", "post"}:
            raise AttributeError(method)
        return lambda path, **kw: getattr(self.http, method)(COORD_URL + path, **kw)


async def started(cluster: Cluster, **overrides) -> Cluster:
    cluster.start_coordinator(**overrides)
    await cluster.tick()
    for table in (USERS, EVENTS):
        assert (await cluster.post("/tables", json=table)).status_code in (CREATED, OK)
    return cluster


async def eventually(condition) -> None:
    deadline = time.monotonic() + POLL_DEADLINE_S
    while not condition():
        assert time.monotonic() < deadline, "condition not reached in time"
        await asyncio.sleep(POLL_STEP_S)


def hold_migration(cluster: Cluster) -> asyncio.Event:
    """The next migration waits after PUT /ring until the returned event is set."""
    gate = asyncio.Event()
    cluster.migrator.settle = gate.wait
    return gate


async def wait_migration(cluster: Cluster) -> None:
    await asyncio.wait_for(asyncio.shield(cluster.migrator.task), POLL_DEADLINE_S)


def item_url(pk: str = PK, table: str = TABLE) -> str:
    return f"/tables/{table}/items/{quote(pk, safe='')}"


def samples(body: str) -> list:
    return [s for family in text_string_to_metric_families(body) for s in family.samples]


def value(body: str, name: str, **labels) -> float:
    (found,) = [s for s in samples(body) if s.name == name and labels.items() <= s.labels.items()]
    return found.value
