from collections.abc import Iterable

import httpx
from fastapi import FastAPI

from kv.http import propagate_trace
from kv.shard.follower import follower_tick
from kv.shard.heartbeat import heartbeat_body
from kv.shard.leader import recover
from kv.shard.membership import ReplicaInfo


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
