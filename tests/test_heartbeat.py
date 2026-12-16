import asyncio

import httpx
import pytest
import respx

from kv.settings import Settings
from kv.shard.app import create_shard_app
from kv.shard.follower import catch_up, follower_tick
from kv.shard.heartbeat import heartbeat_body, heartbeat_loop
from kv.shard.log import Entry
from kv.shard.membership import Membership, ReplicaInfo

COORDINATOR_URL = "http://coord:9000"
SHARDS_URL = f"{COORDINATOR_URL}/shards"
LEADER_URL = "http://leader:8001"
FOLLOWER_URL = "http://follower:8002"
SHARD_ID = "s1"
LEADER_ID = "r1"
FOLLOWER_ID = "r2"
INCARNATION = "inc-1"
TABLE = "users"
HEARTBEAT_S = 0.01
LOOP_WAIT_S = 0.2
SERVER_ERROR = 500
CREATED = 201
LAST_TS = 2.5
LEADER_ENTRIES = 150
FOLLOWER_ENTRIES = 50
MISSING_ENTRIES = LEADER_ENTRIES - FOLLOWER_ENTRIES
PAGE = 30
BUILD_VERSION = "0123abc"


def make_settings(tmp_path, name, role, url, **kw):
    return Settings(
        role="shard",
        shard_id=SHARD_ID,
        replica_id=name,
        replica_role=role,
        advertise_url=url,
        coordinator_url=COORDINATOR_URL,
        data_dir=tmp_path / name,
        heartbeat_s=HEARTBEAT_S,
        **kw,
    )


def entries(start, stop):
    return [
        Entry(i, "put", TABLE, f"k{i}", None, {"n": i}, float(i), i, "")
        for i in range(start, stop + 1)
    ]


def view(replica_id, role, url, last_offset=0, alive=True):
    return {
        "replica_id": replica_id,
        "url": url,
        "role": role,
        "alive": alive,
        "last_offset": last_offset,
        "lag_records": 0,
        "lag_seconds": 0.0,
    }


def reply(*views):
    return {"shard_id": SHARD_ID, "replicas": list(views)}


async def noop():
    return None


async def run_loop(client, settings, replica, membership, on_tick=noop, wait=LOOP_WAIT_S):
    task = asyncio.create_task(
        heartbeat_loop(client, settings, replica, membership, INCARNATION, on_tick)
    )
    await asyncio.sleep(wait)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def test_heartbeat_body_carries_offset(tmp_path):
    settings = make_settings(tmp_path, FOLLOWER_ID, "follower", FOLLOWER_URL, version=BUILD_VERSION)
    app = create_shard_app(settings, client=httpx.AsyncClient())
    replica = app.state.replica
    replica.apply_entries(
        [
            Entry(1, "put", TABLE, "a", None, {}, 1.0, 1, ""),
            Entry(2, "put", TABLE, "b", None, {}, LAST_TS, 2, ""),
        ]
    )
    assert heartbeat_body(settings, replica, INCARNATION) == {
        "shard_id": SHARD_ID,
        "replica_id": FOLLOWER_ID,
        "url": FOLLOWER_URL,
        "role": "follower",
        "incarnation": INCARNATION,
        "last_offset": 2,
        "last_ts": LAST_TS,
        "version": BUILD_VERSION,
    }


@respx.mock
async def test_heartbeat_updates_membership(tmp_path):
    settings = make_settings(tmp_path, FOLLOWER_ID, "follower", FOLLOWER_URL)
    replica = create_shard_app(settings, client=httpx.AsyncClient()).state.replica
    membership = Membership()
    respx.post(SHARDS_URL).respond(
        CREATED,
        json=reply(
            view(LEADER_ID, "leader", LEADER_URL, 7), view(FOLLOWER_ID, "follower", FOLLOWER_URL)
        ),
    )
    async with httpx.AsyncClient() as client:
        await run_loop(client, settings, replica, membership)
    assert membership.leader().replica_id == LEADER_ID
    assert membership.leader().last_offset == 7


@respx.mock
async def test_heartbeat_failure_not_fatal(tmp_path):
    settings = make_settings(tmp_path, FOLLOWER_ID, "follower", FOLLOWER_URL)
    replica = create_shard_app(settings, client=httpx.AsyncClient()).state.replica
    membership = Membership()
    route = respx.post(SHARDS_URL)
    route.side_effect = [
        httpx.Response(SERVER_ERROR),
        httpx.Response(CREATED, json=reply(view(LEADER_ID, "leader", LEADER_URL))),
    ]
    async with httpx.AsyncClient() as client:
        await run_loop(client, settings, replica, membership)
    assert route.call_count == 2
    assert membership.leader().replica_id == LEADER_ID


def leader_and_follower(tmp_path, **follower_kw):
    leader_settings = make_settings(tmp_path, LEADER_ID, "leader", LEADER_URL)
    follower_settings = make_settings(
        tmp_path, FOLLOWER_ID, "follower", FOLLOWER_URL, **follower_kw
    )
    leader = create_shard_app(leader_settings, client=httpx.AsyncClient())
    follower = create_shard_app(follower_settings, client=httpx.AsyncClient())
    leader.state.replica.apply_entries(entries(1, LEADER_ENTRIES))
    follower.state.replica.apply_entries(entries(1, FOLLOWER_ENTRIES))
    return leader, follower, follower_settings


async def test_catch_up_pulls_only_missing_range(tmp_path):
    leader, follower, _ = leader_and_follower(tmp_path)
    seen = []
    inner = httpx.ASGITransport(app=leader)

    async def spy(request):
        seen.append(request.url.params["after"])
        return await inner.handle_async_request(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(spy))
    applied = await catch_up(client, LEADER_URL, follower.state.replica, page=PAGE)
    assert applied == MISSING_ENTRIES
    assert seen[0] == str(FOLLOWER_ENTRIES)
    assert follower.state.replica.log.last_offset == LEADER_ENTRIES


@pytest.mark.parametrize("catchup, expected", [(True, MISSING_ENTRIES), (False, 0)])
async def test_catchup_disabled_switch(tmp_path, catchup, expected):
    leader, follower, settings = leader_and_follower(tmp_path, catchup=catchup)
    membership = Membership()
    membership.update(
        [ReplicaInfo.from_json(view(LEADER_ID, "leader", LEADER_URL, LEADER_ENTRIES))]
    )
    requests = []
    inner = httpx.ASGITransport(app=leader)

    async def spy(request):
        requests.append(request)
        return await inner.handle_async_request(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(spy))
    await follower_tick(client, settings, follower.state.replica, membership)
    assert len(requests) > 0 if catchup else requests == []
    assert follower.state.replica.log.last_offset == FOLLOWER_ENTRIES + expected
