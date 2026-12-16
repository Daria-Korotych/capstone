from itertools import count

import pytest
from cluster import (
    CREATED,
    ITEM_V1,
    ITEM_V2,
    LEADER_SUFFIX,
    OK,
    REPLICA_SUFFIXES,
    SHARD_IDS,
    TABLE,
    Cluster,
    hold_migration,
    item_url,
    replica_id,
    value,
)

from kv.settings import DEFAULT_DEAD_AFTER_S, DEFAULT_VERSION
from kv.shard.log import Entry

RING_PATH = "/ring"
OLD_SHARD, NEW_SHARD = SHARD_IDS
ONE_SHARD = (OLD_SHARD,)
TWO_SHARDS = [OLD_SHARD, NEW_SHARD]
NO_CONTENT, ACCEPTED, BAD_REQUEST, NOT_FOUND, CONFLICT, UNAVAILABLE = 204, 202, 400, 404, 409, 503
ROUTED_KEYS = 100
SEEDED_KEYS = 20
DEAD_SUFFIX = "r3"
REPEATED_SHARDS = [OLD_SHARD, OLD_SHARD]
PAST_DEAD_S = DEFAULT_DEAD_AFTER_S + 1
MISSING_PK_PREFIX = "never-written-"
IDLE, RUNNING = 0, 1
STALE_HLC, STALE_TS, STALE_ITEM = 1, 1.0, {"name": "stale"}
WITHOUT_READ_QUORUM = ("r2", "r3")


@pytest.fixture
def cluster_one_shard(cluster_one_shard):
    """These tests see the ring mid-migration: the migrator never gets past its settle pause."""
    hold_migration(cluster_one_shard)
    return cluster_one_shard


def pk(i: int) -> str:
    return f"k{i}"


async def seed(cluster: Cluster) -> list[str]:
    """Writes SEEDED_KEYS items under the one-shard ring, then grows the ring to two shards."""
    pks = [pk(i) for i in range(SEEDED_KEYS)]
    for key in pks:
        assert (await cluster.put(item_url(key), json=ITEM_V1)).status_code == CREATED
    assert (await cluster.put(RING_PATH, json={"shards": TWO_SHARDS})).status_code == ACCEPTED
    return pks


def moved(cluster: Cluster, pks: list[str]) -> str:
    """A key whose owner changed to the new shard."""
    return next(key for key in pks if cluster.owner(key) == NEW_SHARD)


def unwritten_moved_pk(cluster: Cluster) -> str:
    """A never-written key whose owner changed to the new shard."""
    return next(
        key
        for key in (f"{MISSING_PK_PREFIX}{i}" for i in count())
        if cluster.owner(key) == NEW_SHARD
    )


def reads_served(cluster: Cluster, shard: str) -> int:
    return sum(
        cluster.replicas[replica_id(shard, suffix)].state.replica.reads
        for suffix in REPLICA_SUFFIXES
    )


async def make_not_ready(cluster: Cluster, shard: str) -> None:
    cluster.stop(replica_id(shard, DEAD_SUFFIX))
    cluster.clock.now += PAST_DEAD_S
    await cluster.tick()


def leader_store(cluster: Cluster, shard: str):
    return cluster.store(replica_id(shard, LEADER_SUFFIX))


def hold_stale_copy(cluster: Cluster, key: str) -> None:
    """What a restarted replica reloads from its log: a key purged from memory long ago."""
    for suffix in REPLICA_SUFFIXES:
        rid = replica_id(NEW_SHARD, suffix)
        stale = Entry(1, "put", TABLE, key, None, STALE_ITEM, STALE_TS, STALE_HLC, rid)
        assert cluster.store(rid).apply(stale)


async def test_new_shard_heartbeat_does_not_join_ring(cluster_one_shard):
    ring = (await cluster_one_shard.get(RING_PATH)).json()
    assert ring["shards"] == list(ONE_SHARD)
    assert ring["previous"] is None
    assert ring["migration"]["state"] == "idle"
    assert all(cluster_one_shard.owner(pk(i)) == OLD_SHARD for i in range(ROUTED_KEYS))


async def test_put_ring_rejects_not_ready_shard(cluster_one_shard):
    await make_not_ready(cluster_one_shard, NEW_SHARD)
    r = await cluster_one_shard.put(RING_PATH, json={"shards": TWO_SHARDS})
    assert r.status_code == BAD_REQUEST
    assert r.json() == {"error": "shard_not_ready", "shard": NEW_SHARD}
    assert (await cluster_one_shard.get(RING_PATH)).json()["shards"] == list(ONE_SHARD)


async def test_put_ring_while_running_is_409(cluster_one_shard):
    first = await cluster_one_shard.put(RING_PATH, json={"shards": TWO_SHARDS})
    assert first.status_code == ACCEPTED
    assert first.json()["migration"]["state"] == "running"
    again = await cluster_one_shard.put(RING_PATH, json={"shards": list(ONE_SHARD)})
    assert again.status_code == CONFLICT
    assert again.json() == {"error": "migration_running"}
    ring = (await cluster_one_shard.get(RING_PATH)).json()
    assert ring["shards"] == TWO_SHARDS
    assert ring["previous"] == list(ONE_SHARD)


async def test_running_migration_outranks_not_ready_shard(cluster_one_shard):
    first = await cluster_one_shard.put(RING_PATH, json={"shards": TWO_SHARDS})
    assert first.status_code == ACCEPTED
    await make_not_ready(cluster_one_shard, NEW_SHARD)
    again = await cluster_one_shard.put(RING_PATH, json={"shards": TWO_SHARDS})
    assert again.status_code == CONFLICT
    assert again.json() == {"error": "migration_running"}


async def test_repeated_shard_ids_are_deduplicated(cluster_one_shard):
    r = await cluster_one_shard.put(RING_PATH, json={"shards": REPEATED_SHARDS})
    assert r.status_code == ACCEPTED
    assert r.json()["shards"] == list(ONE_SHARD)
    assert (await cluster_one_shard.get(RING_PATH)).json()["shards"] == list(ONE_SHARD)


async def test_put_empty_ring_is_400(cluster_one_shard):
    r = await cluster_one_shard.put(RING_PATH, json={"shards": []})
    assert r.status_code == BAD_REQUEST
    assert r.json() == {"error": "empty_ring"}


async def test_put_ring_without_shards_is_400(cluster_one_shard):
    r = await cluster_one_shard.put(RING_PATH, json={})
    assert r.status_code == BAD_REQUEST
    assert r.json()["error"] == "bad_request"


async def test_read_falls_back_to_previous_owner(cluster_one_shard):
    key = moved(cluster_one_shard, await seed(cluster_one_shard))
    assert leader_store(cluster_one_shard, NEW_SHARD).get(TABLE, key, None) is None
    r = await cluster_one_shard.get(item_url(key))
    assert r.status_code == OK
    assert r.json() == {"user_id": key, **ITEM_V1}
    assert (await cluster_one_shard.head(item_url(key))).status_code == OK


async def test_missing_key_is_404_on_both_owners(cluster_one_shard):
    await seed(cluster_one_shard)
    key = unwritten_moved_pk(cluster_one_shard)
    previous_reads = reads_served(cluster_one_shard, OLD_SHARD)
    assert (await cluster_one_shard.get(item_url(key))).status_code == NOT_FOUND
    assert reads_served(cluster_one_shard, OLD_SHARD) > previous_reads  # it was asked too


async def test_tombstone_on_new_owner_wins(cluster_one_shard):
    key = moved(cluster_one_shard, await seed(cluster_one_shard))
    assert (await cluster_one_shard.delete(item_url(key))).status_code == NO_CONTENT
    assert (await cluster_one_shard.get(item_url(key))).status_code == NOT_FOUND
    assert (await cluster_one_shard.head(item_url(key))).status_code == NOT_FOUND


async def test_stale_copy_on_new_owner_loses_to_previous_owner(cluster_one_shard):
    key = moved(cluster_one_shard, await seed(cluster_one_shard))
    hold_stale_copy(cluster_one_shard, key)
    assert (await cluster_one_shard.get(item_url(key))).json() == {"user_id": key, **ITEM_V1}


async def test_stale_copy_on_new_owner_does_not_resurrect_deleted_key(cluster_one_shard):
    pks = [pk(i) for i in range(SEEDED_KEYS)]
    for key in pks:
        assert (await cluster_one_shard.put(item_url(key), json=ITEM_V1)).status_code == CREATED
        assert (await cluster_one_shard.delete(item_url(key))).status_code == NO_CONTENT
    grown = await cluster_one_shard.put(RING_PATH, json={"shards": TWO_SHARDS})
    assert grown.status_code == ACCEPTED
    key = moved(cluster_one_shard, pks)
    hold_stale_copy(cluster_one_shard, key)
    assert (await cluster_one_shard.get(item_url(key))).status_code == NOT_FOUND
    assert (await cluster_one_shard.head(item_url(key))).status_code == NOT_FOUND


@pytest.mark.parametrize("shard", SHARD_IDS)
async def test_read_needs_quorum_of_both_owners(cluster_one_shard, shard):
    key = moved(cluster_one_shard, await seed(cluster_one_shard))
    assert (await cluster_one_shard.put(item_url(key), json=ITEM_V2)).status_code == CREATED
    for suffix in WITHOUT_READ_QUORUM:
        cluster_one_shard.stop(replica_id(shard, suffix))
    r = await cluster_one_shard.get(item_url(key))
    assert r.status_code == UNAVAILABLE
    assert r.json() == {"error": "read_quorum_not_reached", "shard": shard}


async def test_write_during_migration_goes_to_new_owner(cluster_one_shard):
    key = moved(cluster_one_shard, await seed(cluster_one_shard))
    assert (await cluster_one_shard.put(item_url(key), json=ITEM_V2)).status_code == CREATED
    assert leader_store(cluster_one_shard, NEW_SHARD).get(TABLE, key, None) is not None
    r = await cluster_one_shard.get(item_url(key))
    assert r.json() == {"user_id": key, **ITEM_V2}


async def test_ring_metrics(cluster_one_shard):
    before = (await cluster_one_shard.get("/metrics")).text
    assert value(before, "kv_ring_shards") == len(ONE_SHARD)
    assert value(before, "kv_migration_active") == IDLE
    assert "kv_migration_keys_total" in before
    await cluster_one_shard.put(RING_PATH, json={"shards": TWO_SHARDS})
    during = (await cluster_one_shard.get("/metrics")).text
    assert value(during, "kv_ring_shards") == len(TWO_SHARDS)
    assert value(during, "kv_migration_active") == RUNNING


async def test_version_endpoint(cluster):
    r = await cluster.get("/version")
    assert r.json() == {"version": DEFAULT_VERSION, "built_at": DEFAULT_VERSION}


async def test_health_reports_version_and_ring(cluster_one_shard):
    health = (await cluster_one_shard.get("/health")).json()
    assert health["version"] == DEFAULT_VERSION
    assert health["ring"] == list(ONE_SHARD)
    assert health["migration"] == "idle"


async def test_health_reports_running_then_failed_migration(cluster_one_shard):
    await cluster_one_shard.put(RING_PATH, json={"shards": TWO_SHARDS})
    assert (await cluster_one_shard.get("/health")).json()["migration"] == "running"
    cluster_one_shard.coordinator.state.ring.fail("test")
    assert (await cluster_one_shard.get("/health")).json()["migration"] == "failed"
