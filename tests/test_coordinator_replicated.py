import logging
import time
from collections import Counter
from datetime import datetime, timedelta
from urllib.parse import quote

import pytest
from cluster import (
    CATALOG_FILE,
    CREATED,
    EVENTS_TABLE,
    LEADER_SUFFIX,
    OK,
    REPLICA_SUFFIXES,
    RING_FILE,
    SHARD_IDS,
    TABLE,
    USERS,
    Cluster,
    N,
    eventually,
    host_of,
    replica_id,
    started,
)
from fastapi.testclient import TestClient

from kv.coordinator.app import create_coordinator_app
from kv.hlc import physical_ms
from kv.settings import DEFAULT_DEAD_AFTER_S, DEFAULT_VERSION, Settings
from kv.shard.log import Entry

PAST_DEAD_S = DEFAULT_DEAD_AFTER_S + 1
SORT_KEYS = ("t1", "t2")
PK = "u1"
ITEM_V1 = {"name": "v1"}
ITEM_V2 = {"name": "v2"}
SPECIAL_PK = "a/b?c#d %25 ключ"
UNKNOWN_TABLE = "nope"
EMPTY_PK_URL = f"/tables/{TABLE}/items/"
OTHER_PK = "u2"
SK_FOR_SIMPLE = "x"
SPREAD_READS = 3_000
READ_QUORUM = 2
READS_PER_REPLICA = SPREAD_READS * READ_QUORUM // N
TOLERANCE = 0.05
STALE_READS = 3
NEXT_READ_FIRST_INDEX = 1
ONE_FALLBACK = 1
CLIENT_CALL_PLUS_LEADER_ATTEMPT = 2
LEADER_ATTEMPTS = 1
BAD_URLS = ["", "s1:8000", "ftp://s1", "http://", "not a url", "http://[", "http://:80"]
NO_CONTENT = 204
BAD_REQUEST, NOT_FOUND, UNAVAILABLE = 400, 404, 503
WEAK_HEADER = "X-Kv-Quorum"
WEAK = "weak"
ETAG = "ETag"
WRITTEN_AT = "X-Kv-Written-At"
MS_PER_S = 1000
WRITTEN_AT_TOLERANCE_S = 60
WRITTEN_AT_ROUNDING_S = 1


def item_url(pk: str = PK, table: str = TABLE) -> str:
    return f"/tables/{table}/items/{quote(pk, safe='')}"


async def test_put_then_get_quorum(cluster):
    assert (await cluster.put(item_url(), json=ITEM_V1)).status_code == CREATED
    response = await cluster.get(item_url())
    assert response.status_code == OK
    assert response.json() == {"user_id": PK, **ITEM_V1}
    assert WEAK_HEADER not in response.headers
    assert (await cluster.put(item_url(), json=ITEM_V2)).status_code == OK
    assert (await cluster.head(item_url())).status_code == OK
    assert (await cluster.delete(item_url())).status_code == NO_CONTENT
    assert (await cluster.get(item_url())).status_code == NOT_FOUND
    assert (await cluster.head(item_url())).status_code == NOT_FOUND
    assert (await cluster.delete(item_url())).status_code == NO_CONTENT


async def test_versions_exposed_as_headers(cluster):
    created = await cluster.put(item_url(), json=ITEM_V1)
    updated = await cluster.put(item_url(), json=ITEM_V2)
    version = int(updated.headers[ETAG].strip('"'))
    assert version > int(created.headers[ETAG].strip('"'))
    read = await cluster.get(item_url())
    assert int(read.headers[ETAG].strip('"')) == version
    written_at = datetime.fromisoformat(read.headers[WRITTEN_AT])
    assert written_at.utcoffset() == timedelta(0)
    assert written_at.timestamp() == pytest.approx(
        physical_ms(version) / MS_PER_S, abs=WRITTEN_AT_ROUNDING_S
    )
    assert abs(written_at.timestamp() - time.time()) < WRITTEN_AT_TOLERANCE_S
    deleted = await cluster.delete(item_url())
    assert int(deleted.headers[ETAG].strip('"')) > version


async def test_reads_spread_over_replicas(cluster):
    assert (await cluster.put(item_url(), json=ITEM_V1)).status_code == CREATED
    for _ in range(SPREAD_READS):
        assert (await cluster.get(item_url())).status_code == OK
    owner = cluster.owner(PK)
    for suffix in REPLICA_SUFFIXES:
        reads = cluster.replicas[replica_id(owner, suffix)].state.replica.reads
        assert reads == pytest.approx(READS_PER_REPLICA, rel=TOLERANCE)


async def stale_follower(cluster: Cluster) -> str:
    """PUT v1 everywhere; r3 misses v2 and comes back without catch-up. Returns r3's id."""
    owner = cluster.owner(PK)
    r3 = replica_id(owner, REPLICA_SUFFIXES[-1])
    assert (await cluster.put(item_url(), json=ITEM_V1)).status_code == CREATED
    await eventually(lambda: cluster.store(r3).get(TABLE, PK, None) is not None)
    cluster.stop(r3)
    return r3


async def test_stale_follower_r1_vs_r2(cluster):
    r3 = await stale_follower(cluster)
    assert (await cluster.put(item_url(), json=ITEM_V2)).status_code == OK
    cluster.start_replica(cluster.owner(PK), REPLICA_SUFFIXES[-1], catchup=False)

    await started(cluster, w=2, r=1)
    names = Counter([(await cluster.get(item_url())).json()["name"] for _ in range(STALE_READS)])
    assert names == {ITEM_V1["name"]: 1, ITEM_V2["name"]: STALE_READS - 1}

    await started(cluster, w=2, r=2)
    for _ in range(STALE_READS):
        assert (await cluster.get(item_url())).json()["name"] == ITEM_V2["name"]
    await cluster.drain()
    replica = cluster.replicas[r3].state.replica
    assert replica.store.get(TABLE, PK, None).offset == 2
    assert replica.log.last_offset == 1  # repair fixes state, not the log


async def test_delete_not_resurrected_by_repair(cluster):
    r3 = await stale_follower(cluster)
    assert (await cluster.delete(item_url())).status_code == NO_CONTENT
    cluster.start_replica(cluster.owner(PK), REPLICA_SUFFIXES[-1], catchup=False)
    await cluster.tick()
    for _ in range(STALE_READS):
        assert (await cluster.get(item_url())).status_code == NOT_FOUND
        assert (await cluster.head(item_url())).status_code == NOT_FOUND
    await cluster.drain()
    tombstone = cluster.store(r3).get(TABLE, PK, None)
    assert (tombstone.op, tombstone.offset) == ("delete", 2)


async def test_leader_down_writes_503_reads_ok(cluster):
    assert (await cluster.put(item_url(), json=ITEM_V1)).status_code == CREATED
    owner = cluster.owner(PK)
    cluster.clock.now += PAST_DEAD_S
    await cluster.tick(*(replica_id(s, f) for s in SHARD_IDS for f in REPLICA_SUFFIXES[1:]))
    response = await cluster.put(item_url(), json=ITEM_V2)
    assert response.status_code == UNAVAILABLE
    assert response.json() == {"error": "leader_unavailable", "shard": owner}
    assert (await cluster.get(item_url())).json()["name"] == ITEM_V1["name"]


async def test_leader_unreachable_or_stale_role_is_leader_unavailable(cluster):
    owner = cluster.owner(PK)
    leader = replica_id(owner, LEADER_SUFFIX)
    cluster.stop(leader)
    response = await cluster.put(item_url(), json=ITEM_V1)
    assert response.status_code == UNAVAILABLE
    assert response.json() == {"error": "leader_unavailable", "shard": owner}

    # The coordinator believes a follower is the leader; it answers 409 not_leader.
    cluster.clock.now += PAST_DEAD_S
    follower = cluster.replicas[replica_id(owner, REPLICA_SUFFIXES[1])].state.replica
    body = {
        "shard_id": owner,
        "replica_id": follower.settings.replica_id,
        "url": follower.settings.advertise_url,
        "role": "leader",
        "incarnation": "stale",
        "last_offset": 0,
        "last_ts": 0.0,
    }
    assert (await cluster.post("/shards", json=body)).status_code == OK
    response = await cluster.delete(item_url())
    assert response.status_code == UNAVAILABLE
    assert response.json() == {"error": "leader_unavailable", "shard": owner}


def leader_hlc(cluster, shard, offset):
    replica = cluster.replicas[replica_id(shard, LEADER_SUFFIX)].state.replica
    return replica.log.read_after(offset - 1, 1)[0].hlc


async def test_leader_503_passes_through(cluster):
    owner = cluster.owner(PK)
    for suffix in REPLICA_SUFFIXES[1:]:
        cluster.stop(replica_id(owner, suffix))
    response = await cluster.put(item_url(), json=ITEM_V1)
    assert response.status_code == UNAVAILABLE
    assert response.json() == {
        "error": "write_quorum_not_reached",
        "version": leader_hlc(cluster, owner, 1),
    }


async def test_read_quorum_not_reached(cluster):
    owner = cluster.owner(PK)
    cluster.clock.now += PAST_DEAD_S
    await cluster.tick(replica_id(owner, LEADER_SUFFIX))
    response = await cluster.get(item_url())
    assert response.status_code == UNAVAILABLE
    assert response.json() == {"error": "read_quorum_not_reached", "shard": owner}
    assert (await cluster.head(item_url())).status_code == UNAVAILABLE


def read_fallbacks(cluster: Cluster, shard: str) -> float:
    registry = cluster.coordinator.state.metrics_registry
    return registry.get_sample_value("kv_read_fallbacks_total", {"shard": shard}) or 0.0


async def test_read_falls_back_to_next_replica(cluster):
    assert (await cluster.put(item_url(), json=ITEM_V1)).status_code == CREATED
    owner = cluster.owner(PK)
    # Peeking advances the round-robin by one, so the next read starts at the second entry.
    peeked = cluster.coordinator.state.registry.read_order(owner)
    cluster.stop(peeked[NEXT_READ_FIRST_INDEX].replica_id)
    response = await cluster.get(item_url())
    assert response.status_code == OK
    assert response.json()["name"] == ITEM_V1["name"]
    assert read_fallbacks(cluster, owner) == ONE_FALLBACK


async def test_read_503_when_replicas_run_out(cluster):
    owner = cluster.owner(PK)
    for suffix in REPLICA_SUFFIXES[1:]:
        cluster.stop(replica_id(owner, suffix))
    response = await cluster.get(item_url())
    assert response.status_code == UNAVAILABLE
    assert response.json() == {"error": "read_quorum_not_reached", "shard": owner}
    assert read_fallbacks(cluster, owner) == ONE_FALLBACK  # one replacement fetch, also dead


async def test_write_not_retried(cluster):
    owner = cluster.owner(PK)
    leader_host = host_of(replica_id(owner, LEADER_SUFFIX))
    cluster.stop(replica_id(owner, LEADER_SUFFIX))
    attempts = []

    async def count(request):
        attempts.append(request.url)

    cluster.http.event_hooks["request"].append(count)
    response = await cluster.put(item_url(), json=ITEM_V1)
    assert response.status_code == UNAVAILABLE
    assert len(attempts) == CLIENT_CALL_PLUS_LEADER_ATTEMPT
    assert sum(leader_host in str(u) for u in attempts) == LEADER_ATTEMPTS


async def test_coordinator_logs_5xx_reason(cluster, caplog):
    owner = cluster.owner(PK)
    cluster.clock.now += PAST_DEAD_S
    await cluster.tick(replica_id(owner, LEADER_SUFFIX))
    with caplog.at_level(logging.WARNING):
        assert (await cluster.get(item_url())).status_code == UNAVAILABLE
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("read_quorum_not_reached" in m and owner in m for m in warnings)
    assert not any(PK in m.split() or f"/{PK}" in m for m in warnings)


async def test_read_transport_errors_count_as_missing(cluster):
    owner = cluster.owner(PK)
    for suffix in REPLICA_SUFFIXES[1:]:
        cluster.stop(replica_id(owner, suffix))
    response = await cluster.get(item_url())
    assert response.status_code == UNAVAILABLE
    assert response.json() == {"error": "read_quorum_not_reached", "shard": owner}


async def test_weak_quorum_header(cluster):
    await started(cluster, w=1, r=1)
    responses = [
        await cluster.put(item_url(), json=ITEM_V1),
        await cluster.get(item_url()),
        await cluster.head(item_url()),
        await cluster.delete(item_url()),
        await cluster.get(item_url()),
        await cluster.get(item_url(table=UNKNOWN_TABLE)),
    ]
    assert all(r.headers[WEAK_HEADER] == WEAK for r in responses)
    assert WEAK_HEADER not in (await cluster.get("/health")).headers

    await started(cluster)
    assert WEAK_HEADER not in (await cluster.get(item_url())).headers


async def test_special_pk_roundtrip_through_replicas(cluster):
    assert (await cluster.put(item_url(SPECIAL_PK), json=ITEM_V1)).status_code == CREATED
    response = await cluster.get(item_url(SPECIAL_PK))
    assert response.json() == {"user_id": SPECIAL_PK, **ITEM_V1}
    owner = cluster.owner(SPECIAL_PK)
    for suffix in REPLICA_SUFFIXES[1:]:
        store = cluster.store(replica_id(owner, suffix))
        await eventually(lambda s=store: s.get(TABLE, SPECIAL_PK, None) is not None)
        assert store.get(TABLE, SPECIAL_PK, None).item == {"user_id": SPECIAL_PK, **ITEM_V1}


async def test_coordinator_restart_recovers(cluster):
    assert (await cluster.put(item_url(), json=ITEM_V1)).status_code == CREATED
    cluster.start_coordinator()
    response = await cluster.get(item_url())  # ring is explicit; replicas not heard from yet
    assert response.status_code == UNAVAILABLE
    assert response.json()["error"] == "read_quorum_not_reached"
    await cluster.tick()
    assert (await cluster.get(item_url())).json()["name"] == ITEM_V1["name"]


async def test_sort_key_is_sent_and_not_hashed(cluster):
    url = item_url(table=EVENTS_TABLE)
    for sk in SORT_KEYS:
        assert (await cluster.put(url, params={"sk": sk}, json={})).status_code == CREATED
    counts = {s: cluster.store(replica_id(s, LEADER_SUFFIX)).live_count() for s in SHARD_IDS}
    assert counts == {s: len(SORT_KEYS) * (s == cluster.owner(PK, EVENTS_TABLE)) for s in counts}
    response = await cluster.get(url, params={"sk": SORT_KEYS[1]})
    assert response.json()["ts"] == SORT_KEYS[1]
    assert (await cluster.get(url, params={"sk": "missing"})).status_code == NOT_FOUND


async def test_unknown_table_404(cluster):
    url = item_url(table=UNKNOWN_TABLE)
    assert (await cluster.put(url, json=ITEM_V1)).status_code == NOT_FOUND
    assert (await cluster.get(url)).status_code == NOT_FOUND
    assert (await cluster.head(url)).status_code == NOT_FOUND
    assert (await cluster.delete(url)).status_code == NOT_FOUND
    assert (await cluster.put(url, json=[1])).status_code == NOT_FOUND


async def test_key_checks_400(cluster):
    for call in (cluster.get, cluster.head, cluster.delete):
        assert (await call(EMPTY_PK_URL)).status_code == BAD_REQUEST
        assert (await call(item_url(table=EVENTS_TABLE))).status_code == BAD_REQUEST
        assert (await call(item_url(), params={"sk": SK_FOR_SIMPLE})).status_code == BAD_REQUEST
    assert (await cluster.put(EMPTY_PK_URL, json=ITEM_V1)).status_code == BAD_REQUEST
    assert (await cluster.put(item_url(), json={"user_id": OTHER_PK})).status_code == BAD_REQUEST
    assert (await cluster.put(item_url(), json=[1])).status_code == BAD_REQUEST


async def test_health_reports_quorum(cluster):
    assert (await cluster.get("/health")).json() == {
        "status": "ok",
        "mode": "sharded",
        "shards": len(SHARD_IDS),
        "n": N,
        "w": 2,
        "r": 2,
        "version": DEFAULT_VERSION,
        "ring": list(SHARD_IDS),
    }


async def test_shards_api(cluster):
    owner = SHARD_IDS[0]
    listed = (await cluster.get("/shards")).json()
    assert [v["shard_id"] for v in listed] == list(SHARD_IDS)
    view = listed[0]["replicas"]
    assert [r["replica_id"] for r in view] == [replica_id(owner, s) for s in REPLICA_SUFFIXES]
    assert all(not r["url"].endswith("/") for r in view)
    assert (await cluster.delete(f"/shards/{owner}")).status_code == NO_CONTENT
    assert (await cluster.delete(f"/shards/{owner}")).status_code == NO_CONTENT
    assert [v["shard_id"] for v in (await cluster.get("/shards")).json()] == [SHARD_IDS[1]]


@pytest.mark.parametrize("url", BAD_URLS)
async def test_heartbeat_rejects_bad_url(cluster, url):
    body = {
        "shard_id": SHARD_IDS[0],
        "replica_id": "x",
        "url": url,
        "role": "follower",
        "incarnation": "i",
        "last_offset": 0,
        "last_ts": 0.0,
    }
    response = await cluster.post("/shards", json=body)
    assert response.status_code == BAD_REQUEST
    assert response.json()["error"] == "bad_request"


def test_sharded_mode_builds_its_own_client(tmp_path):
    settings = Settings(
        role="coordinator",
        catalog_path=tmp_path / CATALOG_FILE,
        ring_state_path=tmp_path / RING_FILE,
    )
    with TestClient(create_coordinator_app(settings)) as client:  # runs the lifespan
        assert client.post("/tables", json=USERS).status_code == CREATED
        response = client.get(item_url())
    assert response.status_code == UNAVAILABLE
    assert response.json() == {"error": "no_shards"}


LOW_HLC = 100
HIGH_HLC = 200
HIGH_OFFSET_LOW_HLC = 9
REPLICA_ID_FOR_ENTRY = "x"
NEW_NAME = "new"
OLD_NAME = "old"


async def test_read_winner_by_hlc(cluster):
    owner = cluster.owner(PK)
    r1, r2, r3 = (cluster.replicas[replica_id(owner, s)].state.replica for s in REPLICA_SUFFIXES)

    def entry(offset, hlc, name):
        return Entry(
            offset,
            "put",
            TABLE,
            PK,
            None,
            {"user_id": PK, "name": name},
            0.0,
            hlc,
            REPLICA_ID_FOR_ENTRY,
        )

    r1.store.apply(entry(1, HIGH_HLC, NEW_NAME))
    r2.store.apply(entry(HIGH_OFFSET_LOW_HLC, LOW_HLC, OLD_NAME))
    await started(cluster, w=2, r=N)
    assert (await cluster.get(item_url())).json()["name"] == NEW_NAME
    await cluster.drain()
    assert r2.store.get(TABLE, PK, None).hlc == HIGH_HLC
    assert r3.store.get(TABLE, PK, None).hlc == HIGH_HLC
