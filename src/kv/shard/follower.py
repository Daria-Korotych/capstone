import httpx

from kv.settings import Settings
from kv.shard.log import Entry
from kv.shard.membership import Membership
from kv.shard.replica import Replica

DEFAULT_PAGE = 1000


async def catch_up(
    client: httpx.AsyncClient, leader_url: str, replica: Replica, page: int = DEFAULT_PAGE
) -> int:
    """Pull the leader's log after our last offset until an empty page; returns entries applied."""
    applied = 0
    while True:
        after = replica.log.last_offset
        resp = await client.get(
            f"{leader_url.rstrip('/')}/internal/log", params={"after": after, "limit": page}
        )
        resp.raise_for_status()
        entries = [Entry.from_json(e) for e in resp.json()["entries"]]
        if not entries:
            return applied
        replica.apply_entries(entries)
        applied += len(entries)


async def follower_tick(
    client: httpx.AsyncClient, settings: Settings, replica: Replica, membership: Membership
) -> None:
    leader = membership.leader()
    if settings.catchup and leader and leader.last_offset > replica.log.last_offset:
        await catch_up(client, leader.url, replica)
