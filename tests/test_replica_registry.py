from collections import Counter

import pytest

from kv.coordinator.models import ReplicaHeartbeat
from kv.coordinator.registry import ReplicaRegistry

SHARD = "shard-1"
DEAD_AFTER_S = 6.0
JUST_ALIVE_S = 5.9
JUST_DEAD_S = 6.1
MAX_LAG = 100
LEADER_OFFSET = 500
LEADER_TS = 100.0
FOLLOWER_OFFSET = 380
FOLLOWER_TS = 97.5
EXPECTED_LAG_RECORDS = 120
EXPECTED_LAG_SECONDS = 2.5
READ_QUORUM = 2
ROUNDS = 30_000
PICKS_PER_REPLICA = ROUNDS * READ_QUORUM // 3
TOLERANCE = 0.05
UNLISTED_SHARD = "shard-9"
URL = "http://r:8000"
SINGLE_READ = 1
ALL_THREE = 3
SKEW_LEADER_OFFSET = 1000
SKEW_LEADER_TS = 200.0
SKEW_R2_ACK = 995
SKEW_R2_ACK_TS = 199.5
SKEW_R3_ACK = 990
SKEW_R3_ACK_TS = 199.0
SKEW_R2_OWN = 800
SKEW_R3_OWN = 790
SKEW_R2_LAG = 5
SKEW_R2_LAG_S = 0.5
SKEW_R3_LAG = 10
SKEW_R3_LAG_S = 1.0
ROUNDS_R1 = 6
RESTARTED_OFFSET = 500
RESTARTED_LAG = SKEW_LEADER_OFFSET - RESTARTED_OFFSET
AHEAD_R2_OFFSET = 520
AHEAD_R3_OFFSET = 510
AHEAD_R3_LAG = AHEAD_R2_OFFSET - AHEAD_R3_OFFSET
LAGGING_R2_ACK = SKEW_LEADER_OFFSET - 150
LAGGING_R3_ACK = SKEW_LEADER_OFFSET - 160
OLD_BUILD = "build-old"
NEW_BUILD = "build-new"


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def hb(
    replica_id,
    role="follower",
    offset=LEADER_OFFSET,
    ts=LEADER_TS,
    incarnation="i1",
    shard=SHARD,
    url=URL,
    follower_acks=None,
    version=None,
):
    return ReplicaHeartbeat(
        shard_id=shard,
        replica_id=replica_id,
        url=url,
        role=role,
        incarnation=incarnation,
        last_offset=offset,
        last_ts=ts,
        follower_acks=follower_acks,
        version=version,
    )


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def registry(clock):
    return ReplicaRegistry(DEAD_AFTER_S, MAX_LAG, clock)


def three_replicas(registry):
    registry.heartbeat(hb("a", "leader"))
    registry.heartbeat(hb("b"))
    registry.heartbeat(hb("c"))


def test_heartbeat_does_not_touch_ring(registry):
    registry.heartbeat(hb("r1", "leader", shard=UNLISTED_SHARD))
    assert not hasattr(registry, "shard_for_key")


def test_ready_needs_leader_and_n_alive(registry, clock):
    registry.heartbeat(hb("a", "leader"))
    registry.heartbeat(hb("b"))
    assert not registry.ready(SHARD, ALL_THREE)
    registry.heartbeat(hb("c"))
    assert registry.ready(SHARD, ALL_THREE)
    clock.now = JUST_DEAD_S
    registry.heartbeat(hb("b"))
    registry.heartbeat(hb("c"))
    registry.heartbeat(hb("d"))
    assert not registry.ready(SHARD, ALL_THREE)  # three alive, leader dead
    assert not registry.ready(UNLISTED_SHARD, ALL_THREE)


def test_heartbeat_reports_new_then_known(registry):
    assert registry.heartbeat(hb("a", "leader"))[0] is True
    is_new, view = registry.heartbeat(hb("a", "leader"))
    assert is_new is False
    assert [r.replica_id for r in view.replicas] == ["a"]


def test_replica_dead_after_timeout(registry, clock):
    three_replicas(registry)
    clock.now = JUST_ALIVE_S
    assert all(r.alive for r in registry.views()[0].replicas)
    clock.now = JUST_DEAD_S
    assert not any(r.alive for r in registry.views()[0].replicas)
    assert registry.read_set(SHARD, READ_QUORUM) == []


def test_view_reports_version_from_latest_heartbeat(registry):
    registry.heartbeat(hb("a", version=OLD_BUILD))
    assert registry.views()[0].replicas[0].version == OLD_BUILD
    registry.heartbeat(hb("a", version=NEW_BUILD))
    assert registry.views()[0].replicas[0].version == NEW_BUILD


def test_incarnation_change_counts_restart(registry):
    registry.heartbeat(hb("a", incarnation="i1"))
    registry.heartbeat(hb("a", incarnation="i1"))
    registry.heartbeat(hb("a", incarnation="i2"))
    assert registry._shards[SHARD]["a"].restarts == 1


def test_url_and_role_update_on_heartbeat(registry):
    registry.heartbeat(hb("a", "follower"))
    registry.heartbeat(hb("a", "leader", url="http://new:8000"))
    leader = registry.leader(SHARD)
    assert leader.url == "http://new:8000"
    assert leader.replica_id == "a"
    assert registry.views()[0].replicas[0].url == "http://new:8000"


def test_lag_records_and_seconds(registry):
    registry.heartbeat(hb("a", "leader", LEADER_OFFSET, LEADER_TS))
    registry.heartbeat(hb("b", "follower", FOLLOWER_OFFSET, FOLLOWER_TS))
    by_id = {r.replica_id: r for r in registry.views()[0].replicas}
    assert by_id["b"].lag_records == EXPECTED_LAG_RECORDS
    assert by_id["b"].lag_seconds == EXPECTED_LAG_SECONDS
    assert by_id["a"].lag_records == 0
    assert by_id["a"].lag_seconds == 0.0


def picks(registry, r, rounds=READ_QUORUM):
    return {rec.replica_id for _ in range(rounds) for rec in registry.read_set(SHARD, r)}


def test_lagging_replica_excluded_from_reads(registry):
    registry.heartbeat(hb("a", "leader", LEADER_OFFSET, LEADER_TS))
    registry.heartbeat(hb("b", "follower", FOLLOWER_OFFSET, FOLLOWER_TS))
    assert picks(registry, SINGLE_READ) == {"a"}
    registry.heartbeat(hb("b", "follower", LEADER_OFFSET, LEADER_TS))
    assert picks(registry, SINGLE_READ) == {"a", "b"}


def ack(offset, ts):
    return {"offset": offset, "ts": ts}


def test_lag_ignores_heartbeat_skew(registry):
    acks = {"r2": ack(SKEW_R2_ACK, SKEW_R2_ACK_TS), "r3": ack(SKEW_R3_ACK, SKEW_R3_ACK_TS)}
    registry.heartbeat(hb("r1", "leader", SKEW_LEADER_OFFSET, SKEW_LEADER_TS, follower_acks=acks))
    registry.heartbeat(hb("r2", "follower", SKEW_R2_OWN, LEADER_TS))
    registry.heartbeat(hb("r3", "follower", SKEW_R3_OWN, LEADER_TS))
    by_id = {r.replica_id: r for r in registry.views()[0].replicas}
    assert (by_id["r1"].lag_records, by_id["r1"].lag_seconds) == (0, 0.0)
    assert (by_id["r2"].lag_records, by_id["r2"].lag_seconds) == (SKEW_R2_LAG, SKEW_R2_LAG_S)
    assert (by_id["r3"].lag_records, by_id["r3"].lag_seconds) == (SKEW_R3_LAG, SKEW_R3_LAG_S)
    assert picks(registry, SINGLE_READ, rounds=ALL_THREE) == {"r1", "r2", "r3"}


def test_leader_lag_is_zero_without_acks(registry):
    registry.heartbeat(hb("r1", "leader", LEADER_OFFSET, LEADER_TS))
    registry.heartbeat(hb("r2", "follower", AHEAD_R2_OFFSET, LEADER_TS))
    registry.heartbeat(hb("r3", "follower", AHEAD_R3_OFFSET, LEADER_TS))
    lag = {r.replica_id: r.lag_records for r in registry.views()[0].replicas}
    assert lag == {"r1": 0, "r2": 0, "r3": AHEAD_R3_LAG}


def test_read_set_tops_up_with_lagging_when_short(registry):
    acks = {"r2": ack(LAGGING_R2_ACK, LEADER_TS), "r3": ack(LAGGING_R3_ACK, LEADER_TS)}
    registry.heartbeat(hb("r1", "leader", SKEW_LEADER_OFFSET, SKEW_LEADER_TS, follower_acks=acks))
    registry.heartbeat(hb("r2", "follower", LAGGING_R2_ACK, LEADER_TS))
    registry.heartbeat(hb("r3", "follower", LAGGING_R3_ACK, LEADER_TS))
    for _ in range(READ_QUORUM):
        chosen = registry.read_set(SHARD, READ_QUORUM)
        assert [r.replica_id for r in chosen] == ["r1", "r2"]


def test_read_set_is_prefix_of_read_order(registry, clock):
    three_replicas(registry)
    full = [rec.replica_id for rec in registry.read_order(SHARD)]
    assert full == ["a", "b", "c"]
    for r in range(1, ALL_THREE + 1):
        fresh = ReplicaRegistry(DEAD_AFTER_S, MAX_LAG, clock)
        three_replicas(fresh)
        assert [rec.replica_id for rec in fresh.read_set(SHARD, r)] == full[:r]


def test_read_order_lists_lagging_last(registry):
    acks = {"r2": ack(LAGGING_R2_ACK, LEADER_TS), "r3": ack(LAGGING_R3_ACK, LEADER_TS)}
    registry.heartbeat(hb("r1", "leader", SKEW_LEADER_OFFSET, SKEW_LEADER_TS, follower_acks=acks))
    registry.heartbeat(hb("r2", "follower", LAGGING_R2_ACK, LEADER_TS))
    registry.heartbeat(hb("r3", "follower", LAGGING_R3_ACK, LEADER_TS))
    assert [r.replica_id for r in registry.read_order(SHARD)] == ["r1", "r2", "r3"]


def test_read_set_round_robin_even(registry):
    three_replicas(registry)
    picks = Counter(
        r.replica_id for _ in range(ROUNDS) for r in registry.read_set(SHARD, READ_QUORUM)
    )
    for replica_id in "abc":
        assert picks[replica_id] == pytest.approx(PICKS_PER_REPLICA, rel=TOLERANCE)


def test_read_set_counter_rotates_when_short(registry):
    registry.heartbeat(hb("a", "leader"))
    assert len(registry.read_set(SHARD, READ_QUORUM)) == 1
    assert registry._read_counters[SHARD] == 1


def test_no_alive_leader(registry, clock):
    registry.heartbeat(hb("a", "leader"))
    registry.heartbeat(hb("b"))
    clock.now = JUST_ALIVE_S
    registry.heartbeat(hb("b"))
    clock.now = JUST_DEAD_S
    assert registry.leader(SHARD) is None


def test_remove_drops_shard_entries(registry):
    three_replicas(registry)
    registry.remove(SHARD)
    assert registry.views() == []


def test_restarted_follower_ignores_stale_leader_ack(registry):
    acks = {"r2": ack(SKEW_R2_ACK, SKEW_R2_ACK_TS), "r3": ack(SKEW_LEADER_OFFSET, SKEW_LEADER_TS)}
    registry.heartbeat(hb("r1", "leader", SKEW_LEADER_OFFSET, SKEW_LEADER_TS, follower_acks=acks))
    registry.heartbeat(hb("r2", "follower", SKEW_R2_ACK, SKEW_R2_ACK_TS, incarnation="i1"))
    registry.heartbeat(hb("r3", "follower", SKEW_LEADER_OFFSET, SKEW_LEADER_TS))
    registry.heartbeat(hb("r2", "follower", RESTARTED_OFFSET, LEADER_TS, incarnation="i2"))
    lag = {r.replica_id: r.lag_records for r in registry.views()[0].replicas}
    assert lag["r2"] == RESTARTED_LAG
    assert picks(registry, SINGLE_READ, rounds=ROUNDS_R1) == {"r1", "r3"}
