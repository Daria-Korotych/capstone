import asyncio

import pytest
from cluster import (
    CREATED,
    ITEM_V1,
    ITEM_V2,
    LEADER_SUFFIX,
    OK,
    REPLICA_SUFFIXES,
    SHARD_IDS,
    Cluster,
    FakeClock,
    eventually,
    hold_migration,
    host_of,
    item_url,
    replica_id,
    value,
    wait_migration,
)

from kv.coordinator import migration
from kv.coordinator.migration import LEADER_WAIT_S, settle_seconds
from kv.settings import Settings

RING_PATH = "/ring"
OLD_SHARD, NEW_SHARD = SHARD_IDS
ONE_SHARD = [OLD_SHARD]
TWO_SHARDS = [OLD_SHARD, NEW_SHARD]
ACCEPTED, NO_CONTENT, NOT_FOUND, CONFLICT = 202, 204, 404, 409
KEY_COUNT = 200
KEYS = [f"k{i}" for i in range(KEY_COUNT)]
SMALL_PAGE = 7  # several scan pages and several imports per migration
NO_RETRY_PAUSE_S = 0.0
IDLE, FAILED = "idle", "failed"
SPINS_BEFORE_HEARTBEAT = 20
REPLICATE_BOUND_S, SHORT_CONNECT_S, SHORT_READ_S = 5.0, 0.5, 1.0
SHORT_REPLICATE_S, LONG_CONNECT_S, LONG_READ_S = 0.2, 0.5, 2.0
OLD_LEADER = replica_id(OLD_SHARD, LEADER_SUFFIX)
NEW_LEADER = replica_id(NEW_SHARD, LEADER_SUFFIX)


async def load(cluster: Cluster, keys: list[str]) -> None:
    for key in keys:
        assert (await cluster.put(item_url(key), json=ITEM_V1)).status_code == CREATED


async def set_ring(cluster: Cluster, shards: list[str]) -> None:
    assert (await cluster.put(RING_PATH, json={"shards": shards})).status_code == ACCEPTED


async def all_readable(cluster: Cluster, keys: list[str]) -> bool:
    return all([(await cluster.get(item_url(k))).status_code == OK for k in keys])


async def crash_mid_migration(cluster: Cluster):
    """PUT /ring, then the coordinator dies before copying; returns the restarted app."""
    hold_migration(cluster)
    await set_ring(cluster, TWO_SHARDS)
    cluster.migrator.task.cancel()
    return cluster.start_coordinator(ring_shards=tuple(ONE_SHARD))


async def no_wait(_: float) -> None:
    await asyncio.sleep(0)


def moved_keys(cluster: Cluster) -> list[str]:
    return [k for k in KEYS if cluster.owner(k) == NEW_SHARD]


async def test_scale_up_moves_only_changed_keys(cluster_one_shard):
    c = cluster_one_shard
    await load(c, KEYS)
    c.migrator.page = SMALL_PAGE
    await set_ring(c, TWO_SHARDS)
    await wait_migration(c)
    moved = moved_keys(c)
    status = c.ring_status()
    assert status["state"] == IDLE
    assert status["copied"] == len(moved)
    assert status["total"] == len(KEYS)
    assert c.coordinator.state.ring.previous is None
    for suffix in REPLICA_SUFFIXES:
        assert c.store_keys(replica_id(NEW_SHARD, suffix)) == set(moved)
        assert c.store_keys(replica_id(OLD_SHARD, suffix)) == set(KEYS) - set(moved)  # purged
    assert await all_readable(c, KEYS)
    metrics = (await c.get("/metrics")).text
    assert value(metrics, "kv_migration_keys_total", result="copied") == len(moved)


async def test_scale_down_moves_everything_back(cluster):
    await load(cluster, KEYS)
    on_second = {k for k in KEYS if cluster.owner(k) == NEW_SHARD}
    await set_ring(cluster, ONE_SHARD)
    await wait_migration(cluster)
    assert cluster.ring_status()["copied"] == len(on_second)
    assert cluster.store_keys(OLD_LEADER) == set(KEYS)
    assert await all_readable(cluster, KEYS)


async def test_write_during_migration_not_overwritten(cluster_one_shard):
    c = cluster_one_shard
    await load(c, KEYS)
    gate = hold_migration(c)
    await set_ring(c, TWO_SHARDS)
    key = moved_keys(c)[0]
    assert (await c.put(item_url(key), json=ITEM_V2)).status_code == CREATED
    gate.set()
    await wait_migration(c)
    assert c.ring_status()["skipped"] == 1
    assert (await c.get(item_url(key))).json()["name"] == ITEM_V2["name"]


async def test_delete_during_migration_not_resurrected(cluster_one_shard):
    c = cluster_one_shard
    await load(c, KEYS)
    gate = hold_migration(c)
    await set_ring(c, TWO_SHARDS)
    key = moved_keys(c)[0]
    assert (await c.delete(item_url(key))).status_code == NO_CONTENT
    gate.set()
    await wait_migration(c)
    assert (await c.get(item_url(key))).status_code == NOT_FOUND


async def test_rerun_same_ring_copies_nothing(cluster_one_shard):
    c = cluster_one_shard
    await load(c, KEYS)
    await set_ring(c, TWO_SHARDS)
    await wait_migration(c)
    await set_ring(c, TWO_SHARDS)
    await wait_migration(c)
    assert c.ring_status()["state"] == IDLE
    assert c.ring_status()["copied"] == 0


async def test_leader_down_marks_failed_and_reads_still_work(cluster_one_shard, monkeypatch):
    monkeypatch.setattr(migration, "RETRY_PAUSE_S", NO_RETRY_PAUSE_S)
    c = cluster_one_shard
    await load(c, KEYS)
    gate = hold_migration(c)
    await set_ring(c, TWO_SHARDS)
    c.stop(NEW_LEADER)
    gate.set()
    await wait_migration(c)
    ring = (await c.get(RING_PATH)).json()
    assert ring["migration"]["state"] == FAILED
    assert ring["migration"]["error"]
    assert ring["previous"] == ONE_SHARD
    assert await all_readable(c, KEYS)
    c.down.discard(host_of(NEW_LEADER))
    await set_ring(c, TWO_SHARDS)  # the retry finishes the job
    await wait_migration(c)
    assert c.ring_status()["state"] == IDLE
    assert c.store_keys(NEW_LEADER) == set(moved_keys(c))


async def test_restart_mid_migration_resumes(cluster_one_shard):
    c = cluster_one_shard
    await load(c, KEYS)
    restarted = await crash_mid_migration(c)
    await c.tick()
    async with restarted.router.lifespan_context(restarted):
        assert await all_readable(c, KEYS)  # fallback reads work before the copy is done
        await wait_migration(c)
    assert c.ring_status()["state"] == IDLE
    assert c.store_keys(NEW_LEADER) == set(moved_keys(c))


async def test_resume_waits_for_leaders_to_heartbeat(cluster_one_shard, monkeypatch):
    monkeypatch.setattr(migration, "RETRY_PAUSE_S", NO_RETRY_PAUSE_S)  # retries alone cannot wait
    c = cluster_one_shard
    await load(c, KEYS)
    restarted = await crash_mid_migration(c)
    c.migrator.sleep = no_wait
    async with restarted.router.lifespan_context(restarted):
        for _ in range(SPINS_BEFORE_HEARTBEAT):
            await asyncio.sleep(0)
        assert not c.migrator.task.done()
        await c.tick()
        await wait_migration(c)
    assert c.ring_status()["state"] == IDLE
    assert c.store_keys(NEW_LEADER) == set(moved_keys(c))


async def test_resume_without_leaders_fails_after_bound(cluster_one_shard):
    c = cluster_one_shard
    restarted = await crash_mid_migration(c)
    clock = FakeClock()

    async def advance(seconds: float) -> None:
        clock.now += seconds
        await asyncio.sleep(0)

    c.migrator.clock, c.migrator.sleep = clock, advance
    async with restarted.router.lifespan_context(restarted):
        await wait_migration(c)
    status = c.ring_status()
    assert status["state"] == FAILED
    assert "leader" in status["error"]
    assert clock.now >= LEADER_WAIT_S


async def test_put_ring_during_purge_is_409_and_ring_not_stuck(cluster_one_shard):
    c = cluster_one_shard
    await load(c, KEYS)
    gate = asyncio.Event()
    purge = c.migrator.purge

    async def held_purge() -> None:
        await gate.wait()
        await purge()

    c.migrator.purge = held_purge
    await set_ring(c, TWO_SHARDS)
    await eventually(lambda: c.ring_status()["state"] == IDLE)
    during = await c.put(RING_PATH, json={"shards": ONE_SHARD})
    assert during.status_code == CONFLICT
    assert during.json() == {"error": "migration_running"}
    assert list(c.coordinator.state.ring.shards) == TWO_SHARDS
    gate.set()
    await wait_migration(c)
    await set_ring(c, ONE_SHARD)
    await wait_migration(c)
    assert c.ring_status()["state"] == IDLE
    assert c.store_keys(OLD_LEADER) == set(KEYS)


@pytest.mark.parametrize(
    ("replicate_s", "connect_s", "read_s", "expected_s"),
    [
        (REPLICATE_BOUND_S, SHORT_CONNECT_S, SHORT_READ_S, 2 * REPLICATE_BOUND_S),
        (SHORT_REPLICATE_S, LONG_CONNECT_S, LONG_READ_S, LONG_CONNECT_S + 2 * LONG_READ_S),
    ],
)
def test_settle_covers_replication_and_http_timeouts(replicate_s, connect_s, read_s, expected_s):
    settings = Settings(
        role="coordinator",
        replicate_timeout_s=replicate_s,
        connect_timeout_s=connect_s,
        read_timeout_s=read_s,
    )
    assert settle_seconds(settings) == pytest.approx(expected_s)


@pytest.mark.parametrize("state", [IDLE, FAILED])
async def test_startup_without_running_migration_starts_nothing(cluster_one_shard, state):
    c = cluster_one_shard
    if state == FAILED:
        gate = hold_migration(c)
        await set_ring(c, TWO_SHARDS)
        c.coordinator.state.ring.fail("test")
        c.migrator.task.cancel()
        gate.set()
    restarted = c.start_coordinator(ring_shards=tuple(ONE_SHARD))
    async with restarted.router.lifespan_context(restarted):
        assert c.migrator.task is None
