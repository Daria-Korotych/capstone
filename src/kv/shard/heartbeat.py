import asyncio
import logging
from collections.abc import Awaitable, Callable

import httpx

from kv.settings import Settings
from kv.shard.membership import Membership, ReplicaInfo
from kv.shard.replica import Replica

log = logging.getLogger(__name__)


def heartbeat_body(settings: Settings, replica: Replica, incarnation: str) -> dict:
    body = {
        "shard_id": settings.shard_id,
        "replica_id": settings.replica_id,
        "url": settings.advertise_url,
        "role": settings.replica_role,
        "incarnation": incarnation,
        "last_offset": replica.log.last_offset,
        "last_ts": replica.log.last_ts,
        "version": settings.version,
    }
    if settings.replica_role == "leader" and replica.replicator is not None:
        body["follower_acks"] = replica.replicator.follower_acks()
    return body


async def heartbeat_loop(
    client: httpx.AsyncClient,
    settings: Settings,
    replica: Replica,
    membership: Membership,
    incarnation: str,
    on_tick: Callable[[], Awaitable[None]],
) -> None:
    """POST /shards every heartbeat_s; the reply is the replica set. Never fatal."""
    target = f"{settings.coordinator_url.rstrip('/')}/shards"
    while True:
        try:
            resp = await client.post(target, json=heartbeat_body(settings, replica, incarnation))
            resp.raise_for_status()
            membership.update([ReplicaInfo.from_json(r) for r in resp.json()["replicas"]])
            await on_tick()
        except Exception as exc:
            log.warning("heartbeat tick failed: %r", exc)
        await asyncio.sleep(settings.heartbeat_s)
