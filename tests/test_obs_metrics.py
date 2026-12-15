from cluster import (
    CREATED,
    Cluster,
    host_of,
    replica_id,
    started,
)
from fastapi.testclient import TestClient
from prometheus_client.parser import text_string_to_metric_families
from test_coordinator_replicated import (
    ITEM_V1,
    NOT_FOUND,
    PK,
    UNAVAILABLE,
    item_url,
)

from kv.coordinator.app import create_coordinator_app
from kv.coordinator.models import FollowerAck, ReplicaHeartbeat
from kv.coordinator.registry import ReplicaRegistry
from kv.obs.metrics import BUCKETS_S
from kv.settings import DEFAULT_DEAD_AFTER_S, DEFAULT_MAX_LAG, Settings
from kv.shard.app import create_shard_app

METRICS_PATH = "/metrics"
SD_PATH = "/sd/targets"
RING_FILE = "ring.json"
TABLE_DEF = {"name": "users", "partition_key": "user_id"}
ITEM_URL = "/tables/users/items/u1"
COORDINATOR_METRICS = (
    "kv_requests_total",
    "kv_request_duration_seconds",
    "kv_upstream_errors_total",
    "kv_read_fallbacks_total",
    "kv_replica_up",
    "kv_replica_lag_records",
    "kv_replica_lag_seconds",
)
REPLICA_METRICS = ("kv_replica_reads_total", "kv_replicate_duration_seconds", "kv_replica_items")
COORDINATOR_ADVERTISE = "coord:9000"
SHARD_ID = "shard-1"
LEADER, LAGGING, DEAD = "r1", "r2", "r3"
REPLICA_URL = "http://{}:8081"
LEADER_OFFSET = 500
LEADER_TS = 100.0
LAGGING_OFFSET = 380
LAGGING_TS = 97.5
ACK_BEHIND = 0
PAST_DEAD_S = DEFAULT_DEAD_AFTER_S + 1
LEADER_ROLE, FOLLOWER_ROLE = "leader", "follower"
COORDINATOR_LABELS = {"role": "coordinator"}
EXPECTED_REPLICA_TARGETS = 5
HISTOGRAM_BUCKET = "kv_request_duration_seconds_bucket"
INF_BUCKET = "+Inf"
ODD_METHODS = ("PATCH", "OPTIONS", "PROPFIND")
OTHER_OP = "other"


def samples(body: str) -> list:
    return [s for family in text_string_to_metric_families(body) for s in family.samples]


def value(body: str, name: str, **labels) -> float:
    (found,) = [s for s in samples(body) if s.name == name and labels.items() <= s.labels.items()]
    return found.value


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def heartbeat(shard: str, suffix: str, role: str, offset=LEADER_OFFSET, ts=LEADER_TS, acks=None):
    rid = replica_id(shard, suffix)
    return ReplicaHeartbeat(
        shard_id=shard,
        replica_id=rid,
        url=REPLICA_URL.format(rid),
        role=role,
        incarnation="i1",
        last_offset=offset,
        last_ts=ts,
        follower_acks=acks,
    )


def coordinator(tmp_path, registry=None, **overrides) -> TestClient:
    settings = Settings(
        role="coordinator",
        mode="single",
        catalog_path=tmp_path / "c.json",
        ring_state_path=tmp_path / RING_FILE,
        **overrides,
    )
    return TestClient(create_coordinator_app(settings, registry=registry))


def new_registry(clock) -> ReplicaRegistry:
    return ReplicaRegistry(DEFAULT_DEAD_AFTER_S, DEFAULT_MAX_LAG, clock)


def test_metrics_exposed_on_both_roles(tmp_path):
    coord = coordinator(tmp_path)
    shard = TestClient(
        create_shard_app(
            Settings(
                role="shard",
                shard_id=SHARD_ID,
                replica_id="r1",
                replica_role=FOLLOWER_ROLE,
                data_dir=tmp_path / "r1",
            )
        )
    )
    coord_body = coord.get(METRICS_PATH)
    shard_body = shard.get(METRICS_PATH)
    assert coord_body.status_code == shard_body.status_code == 200
    assert all(name in coord_body.text for name in COORDINATOR_METRICS)
    assert all(name in shard_body.text for name in REPLICA_METRICS)
    assert not any(name in shard_body.text for name in COORDINATOR_METRICS)


def test_request_counted_by_op_and_status(tmp_path):
    client = coordinator(tmp_path)
    client.post("/tables", json=TABLE_DEF)
    assert client.put(ITEM_URL, json=ITEM_V1).status_code == CREATED
    assert client.get(ITEM_URL.replace("u1", "missing")).status_code == NOT_FOUND
    body = client.get(METRICS_PATH).text
    assert value(body, "kv_requests_total", op="put", status="2xx") == 1
    assert value(body, "kv_requests_total", op="get", status="4xx") == 1
    assert 'op="head"' not in body


def test_unlisted_methods_share_one_op_label(tmp_path):
    client = coordinator(tmp_path)
    for method in ODD_METHODS:
        client.request(method, ITEM_URL)
    body = client.get(METRICS_PATH).text
    assert value(body, "kv_requests_total", op=OTHER_OP, status="4xx") == len(ODD_METHODS)
    assert not any(f'op="{method.lower()}"' in body for method in ODD_METHODS)


async def test_upstream_error_reason(tmp_path):
    cluster = Cluster(tmp_path)
    await started(cluster)
    try:
        for shard in ("shard-1", "shard-2"):
            cluster.stop(replica_id(shard, LEADER))
        cluster.coordinator.state.registry._clock.now += PAST_DEAD_S
        await cluster.tick()
        response = await cluster.put(item_url(), json=ITEM_V1)
        assert response.status_code == UNAVAILABLE
        body = (await cluster.get(METRICS_PATH)).text
        assert value(body, "kv_upstream_errors_total", reason="leader_unavailable") == 1
        assert value(body, "kv_requests_total", op="put", status="5xx") == 1
    finally:
        await cluster.close()


def test_replica_up_and_lag_from_registry(tmp_path):
    clock = FakeClock()
    registry = new_registry(clock)
    registry.heartbeat(heartbeat(SHARD_ID, DEAD, FOLLOWER_ROLE))
    clock.now += PAST_DEAD_S
    acks = {
        replica_id(SHARD_ID, LAGGING): FollowerAck(offset=LAGGING_OFFSET, ts=LAGGING_TS),
    }
    registry.heartbeat(heartbeat(SHARD_ID, LEADER, LEADER_ROLE, acks=acks))
    registry.heartbeat(heartbeat(SHARD_ID, LAGGING, FOLLOWER_ROLE, LAGGING_OFFSET, LAGGING_TS))
    views = {v.replica_id: v for v in registry.views()[0].replicas}
    body = coordinator(tmp_path, registry).get(METRICS_PATH).text
    dead_id, lagging_id = replica_id(SHARD_ID, DEAD), replica_id(SHARD_ID, LAGGING)
    assert value(body, "kv_replica_up", replica=dead_id, role=FOLLOWER_ROLE) == 0
    assert value(body, "kv_replica_up", replica=lagging_id, role=FOLLOWER_ROLE) == 1
    assert views[lagging_id].lag_seconds > 0
    assert (
        value(body, "kv_replica_lag_seconds", replica=lagging_id) == views[lagging_id].lag_seconds
    )
    assert value(body, "kv_replica_lag_records", replica=lagging_id) == (
        views[lagging_id].lag_records
    )


def test_sd_targets_lists_alive_replicas(tmp_path):
    clock = FakeClock()
    registry = new_registry(clock)
    dead = replica_id("shard-2", "r3")
    registry.heartbeat(heartbeat("shard-2", "r3", FOLLOWER_ROLE))
    clock.now += PAST_DEAD_S
    for shard in ("shard-1", "shard-2"):
        registry.heartbeat(heartbeat(shard, "r1", LEADER_ROLE))
        registry.heartbeat(heartbeat(shard, "r2", FOLLOWER_ROLE))
    registry.heartbeat(heartbeat("shard-1", "r3", FOLLOWER_ROLE))
    client = coordinator(tmp_path, registry, advertise_url=COORDINATOR_ADVERTISE)
    groups = client.get(SD_PATH).json()
    assert groups[0] == {"targets": [COORDINATOR_ADVERTISE], "labels": COORDINATOR_LABELS}
    replicas = groups[1:]
    assert len(replicas) == EXPECTED_REPLICA_TARGETS
    assert all("://" not in t for g in replicas for t in g["targets"])
    assert {g["labels"]["replica"] for g in replicas}.isdisjoint({dead})
    leader = next(g for g in replicas if g["labels"]["replica"] == "shard-1-r1")
    assert leader == {
        "targets": ["shard-1-r1:8081"],
        "labels": {"role": LEADER_ROLE, "shard": "shard-1", "replica": "shard-1-r1"},
    }


def test_sd_targets_omit_coordinator_when_unadvertised(tmp_path):
    assert coordinator(tmp_path).get(SD_PATH).json() == []


def test_histogram_buckets(tmp_path):
    client = coordinator(tmp_path)
    client.post("/tables", json=TABLE_DEF)
    client.put(ITEM_URL, json=ITEM_V1)
    bounds = {
        s.labels["le"]
        for s in samples(client.get(METRICS_PATH).text)
        if s.name == HISTOGRAM_BUCKET and s.labels["op"] == "put"
    }
    assert bounds == {str(float(b)) for b in BUCKETS_S} | {INF_BUCKET}


def test_replica_reads_items_and_replicate_duration(tmp_path):
    shard = TestClient(
        create_shard_app(
            Settings(
                role="shard",
                shard_id=SHARD_ID,
                replica_id="r1",
                replica_role=FOLLOWER_ROLE,
                data_dir=tmp_path / "r1",
            )
        )
    )
    shard.get("/internal/items/users/u1")
    body = shard.get(METRICS_PATH).text
    assert value(body, "kv_replica_reads_total", shard=SHARD_ID, replica="r1") == 1
    assert value(body, "kv_replica_items", shard=SHARD_ID, replica="r1") == 0


async def test_leader_times_replication(tmp_path):
    cluster = Cluster(tmp_path)
    await started(cluster)
    try:
        assert (await cluster.put(item_url(), json=ITEM_V1)).status_code == CREATED
        shard = cluster.owner(PK)
        leader_host = host_of(replica_id(shard, LEADER))
        body = (await cluster.http.get(f"http://{leader_host}{METRICS_PATH}")).text
        assert value(body, "kv_replicate_duration_seconds_count", shard=shard) == 1
    finally:
        await cluster.close()
