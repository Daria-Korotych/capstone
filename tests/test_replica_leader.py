import asyncio
import time

import httpx
import pytest

from kv.hlc import HybridClock
from kv.settings import Settings
from kv.shard.app import LOG_FILE, create_shard_app
from kv.shard.heartbeat import heartbeat_body
from kv.shard.leader import FollowerLink, recover
from kv.shard.log import Entry, ReplicationLog
from kv.shard.membership import ReplicaInfo
from kv.shard.replica import QuorumNotReached, Replica
from kv.storage import VersionedStore

SHARD_ID = "s1"
LEADER_ID = "r1"
F1_ID = "r2"
F2_ID = "r3"
LEADER_HOST = "leader:8001"
F1_HOST = "f1:8002"
F2_HOST = "f2:8003"
HOSTS = {LEADER_ID: LEADER_HOST, F1_ID: F1_HOST, F2_ID: F2_HOST}
FOLLOWER_IDS = (F1_ID, F2_ID)
N = 3
TABLE = "users"
PK = "u1"
ITEM = {"id": PK, "name": "Ann"}
REPLICATE_TIMEOUT_S = 0.2
# 8x50 concurrent writes queue behind each other; on a slow CI runner 0.2 s turns into 503s.
CONCURRENT_REPLICATE_TIMEOUT_S = 2.0
QUORUM_SLACK_S = 0.5
POLL_DEADLINE_S = 5.0
POLL_STEP_S = 0.01
CREATED = 201
OK = 200
NO_CONTENT = 204
CONFLICT = 409
UNAVAILABLE = 503
WRITERS = 8
WRITES_PER_WRITER = 50
TOTAL_WRITES = WRITERS * WRITES_PER_WRITER
LOG_READ_LIMIT = 1000
LAGGING_WRITES = 20
WRITES_BEFORE_CRASH = 10
LINES_KEPT_AFTER_CRASH = 7
ACKED_WRITES = 5
TRUNCATED_OFFSET = 2
INCARNATION = "inc-1"


def url(host, pk=PK):
    return f"http://{host}/internal/items/{TABLE}/{pk}"


class Net:
    """In-process network of replica apps; hosts in `down` refuse connections."""

    def __init__(self):
        self.apps = {}
        self.down = set()
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self._route))

    async def _route(self, request):
        host = f"{request.url.host}:{request.url.port}"
        if host in self.down:
            raise httpx.ConnectError("connection refused", request=request)
        return await httpx.ASGITransport(app=self.apps[host]).handle_async_request(request)


def make_app(net, tmp_path, replica_id, replicate_timeout_s=REPLICATE_TIMEOUT_S):
    settings = Settings(
        role="shard",
        shard_id=SHARD_ID,
        replica_id=replica_id,
        replica_role="leader" if replica_id == LEADER_ID else "follower",
        advertise_url=f"http://{HOSTS[replica_id]}",
        data_dir=tmp_path / replica_id,
        replicate_timeout_s=replicate_timeout_s,
        n=N,
    )
    app = create_shard_app(settings, client=net.client)
    net.apps[HOSTS[replica_id]] = app
    return app


def see_followers(app, net, *follower_ids, reported_offset=None):
    """Membership as the coordinator reports it; `reported_offset` simulates a stale view."""
    replicas = [ReplicaInfo(LEADER_ID, f"http://{LEADER_HOST}", "leader", True, 0)]
    for fid in follower_ids:
        last = net.apps[HOSTS[fid]].state.replica.log.last_offset
        if reported_offset is not None:
            last = reported_offset
        replicas.append(ReplicaInfo(fid, f"http://{HOSTS[fid]}", "follower", True, last))
    app.state.membership.update(replicas)


async def recover_leader(app, net, *follower_ids, reported_offset=None):
    see_followers(app, net, *follower_ids, reported_offset=reported_offset)
    return await recover(net.client, app.state.replica, app.state.membership, N)


@pytest.fixture
def replicate_timeout_s():
    return REPLICATE_TIMEOUT_S


@pytest.fixture
async def cluster(tmp_path, replicate_timeout_s):
    net = Net()
    apps = {rid: make_app(net, tmp_path, rid, replicate_timeout_s) for rid in HOSTS}
    assert await recover_leader(apps[LEADER_ID], net, *FOLLOWER_IDS)
    yield net, apps
    for app in net.apps.values():
        await app.state.replica.replicator.close()


async def put(net, pk=PK, w=2, host=LEADER_HOST, item=ITEM):
    return await net.client.put(url(host, pk), params={"w": w}, json=item)


def hlc_at(app, offset):
    return app.state.replica.log.read_after(offset - 1, 1)[0].hlc


def offsets(app):
    return app.state.replica.log.last_offset


async def eventually(condition):
    deadline = time.monotonic() + POLL_DEADLINE_S
    while not condition():
        assert time.monotonic() < deadline, "condition not reached in time"
        await asyncio.sleep(POLL_STEP_S)


async def test_write_w2_waits_for_one_follower(cluster):
    net, apps = cluster
    response = await put(net)
    assert response.status_code == CREATED
    assert response.headers["ETag"] == f'"{hlc_at(apps[LEADER_ID], 1)}"'
    assert response.json() == ITEM
    assert max(offsets(apps[F1_ID]), offsets(apps[F2_ID])) == 1


async def test_put_replace_and_delete(cluster):
    net, apps = cluster
    assert (await put(net)).status_code == CREATED
    replaced = await put(net)
    assert replaced.status_code == OK
    assert replaced.headers["ETag"] == f'"{hlc_at(apps[LEADER_ID], 2)}"'
    deleted = await net.client.delete(url(LEADER_HOST), params={"w": 2})
    assert deleted.status_code == NO_CONTENT
    assert deleted.headers["ETag"] == f'"{hlc_at(apps[LEADER_ID], 3)}"'
    assert (await net.client.get(url(LEADER_HOST))).json()["op"] == "delete"
    assert (await put(net)).status_code == CREATED


async def test_write_w2_with_both_followers_down(cluster):
    net, apps = cluster
    net.down |= {F1_HOST, F2_HOST}
    started = time.monotonic()
    response = await put(net)
    assert time.monotonic() - started < REPLICATE_TIMEOUT_S + QUORUM_SLACK_S
    assert response.status_code == UNAVAILABLE
    assert response.json() == {
        "error": "write_quorum_not_reached",
        "version": hlc_at(apps[LEADER_ID], 1),
    }
    visible = await net.client.get(url(LEADER_HOST))
    assert visible.json()["item"] == ITEM


async def test_write_w1_does_not_wait(cluster):
    net, _ = cluster
    net.down |= {F1_HOST, F2_HOST}
    assert (await put(net, w=1)).status_code == CREATED


async def test_follower_rejects_writes(cluster):
    net, _ = cluster
    response = await put(net, host=F1_HOST)
    assert response.status_code == CONFLICT
    assert response.json() == {"error": "not_leader"}


@pytest.mark.parametrize("replicate_timeout_s", [CONCURRENT_REPLICATE_TIMEOUT_S])
async def test_concurrent_writes_replicate_in_order(cluster):
    net, apps = cluster
    assert (
        apps[LEADER_ID].state.replica.settings.replicate_timeout_s == CONCURRENT_REPLICATE_TIMEOUT_S
    )

    async def writer(n):
        for i in range(WRITES_PER_WRITER):
            assert (await put(net, pk=f"w{n}-{i}")).status_code == CREATED

    await asyncio.gather(*(writer(n) for n in range(WRITERS)))
    await eventually(lambda: all(offsets(apps[f]) == TOTAL_WRITES for f in FOLLOWER_IDS))
    expected = apps[LEADER_ID].state.replica.log.read_after(0, LOG_READ_LIMIT)
    assert len(expected) == TOTAL_WRITES
    for fid in FOLLOWER_IDS:
        assert apps[fid].state.replica.log.read_after(0, LOG_READ_LIMIT) == expected


async def test_lagging_follower_gets_range_on_gap(cluster):
    net, apps = cluster
    net.down.add(F1_HOST)
    for i in range(LAGGING_WRITES):
        assert (await put(net, pk=f"k{i}")).status_code == CREATED
    assert offsets(apps[F1_ID]) == 0
    net.down.clear()
    assert (await put(net, pk="last")).status_code == CREATED
    await eventually(lambda: offsets(apps[F1_ID]) == LAGGING_WRITES + 1)


async def test_follower_link_tracks_acked_offset_and_ts(cluster):
    net, apps = cluster
    leader = apps[LEADER_ID].state.replica
    for i in range(ACKED_WRITES):
        assert (await put(net, pk=f"k{i}", w=N)).status_code == CREATED
    last_entry = leader.log.read_after(ACKED_WRITES - 1, 1)[0]
    link = leader.replicator._links[f"http://{F1_HOST}"]
    assert (link.acked_offset, link.acked_ts) == (ACKED_WRITES, last_entry.ts)
    body = heartbeat_body(leader.settings, leader, INCARNATION)
    assert body["follower_acks"][F1_ID] == {"offset": ACKED_WRITES, "ts": last_entry.ts}


async def test_follower_link_ack_drops_to_gap_offset(cluster):
    net, apps = cluster
    leader = apps[LEADER_ID].state.replica
    for i in range(ACKED_WRITES):
        assert (await put(net, pk=f"k{i}", w=N)).status_code == CREATED
    entries = leader.log.read_after(0, ACKED_WRITES)
    replies = iter(
        [httpx.Response(CONFLICT, json={"error": "gap", "last_offset": TRUNCATED_OFFSET})]
    )

    def truncated_follower(request):
        reply = next(replies, None)
        if reply is None:
            raise httpx.ConnectError("connection refused", request=request)
        return reply

    client = httpx.AsyncClient(transport=httpx.MockTransport(truncated_follower))
    link = FollowerLink(client, f"http://{F1_HOST}", leader.log)
    link.acked_offset, link.acked_ts = ACKED_WRITES, entries[-1].ts
    with pytest.raises(httpx.ConnectError):
        await link.send(entries[-1])
    await link.close()
    assert (link.acked_offset, link.acked_ts) == (
        TRUNCATED_OFFSET,
        entries[TRUNCATED_OFFSET - 1].ts,
    )


async def crash_leader(net, apps, tmp_path):
    """Leader acks WRITES_BEFORE_CRASH on all replicas, then restarts with a truncated log."""
    for i in range(WRITES_BEFORE_CRASH):
        assert (await put(net, pk=f"k{i}", w=N)).status_code == CREATED
    await apps[LEADER_ID].state.replica.replicator.close()
    log_path = tmp_path / LEADER_ID / LOG_FILE
    lines = log_path.read_text().splitlines(keepends=True)
    log_path.write_text("".join(lines[:LINES_KEPT_AFTER_CRASH]))
    return make_app(net, tmp_path, LEADER_ID)


async def test_leader_recovers_tail_from_follower(cluster, tmp_path):
    net, apps = cluster
    leader = await crash_leader(net, apps, tmp_path)
    assert offsets(leader) == LINES_KEPT_AFTER_CRASH
    recovering = await put(net)
    assert recovering.status_code == UNAVAILABLE
    assert recovering.json() == {"error": "leader_recovering"}

    assert not await recover_leader(leader, net, F1_ID)
    assert (await put(net)).status_code == UNAVAILABLE

    assert await recover_leader(leader, net, *FOLLOWER_IDS)
    assert offsets(leader) == WRITES_BEFORE_CRASH
    response = await put(net)
    assert response.status_code == CREATED
    assert response.headers["ETag"] == f'"{hlc_at(leader, WRITES_BEFORE_CRASH + 1)}"'


async def test_recovery_waits_for_all_followers(tmp_path):
    net = Net()
    apps = {rid: make_app(net, tmp_path, rid) for rid in HOSTS}
    leader = apps[LEADER_ID]
    assert not await recover_leader(leader, net, F1_ID)
    assert not leader.state.replica.ready


async def test_recovery_pulls_despite_stale_membership_offsets(cluster, tmp_path):
    net, apps = cluster
    leader = await crash_leader(net, apps, tmp_path)
    stale = LINES_KEPT_AFTER_CRASH
    assert await recover_leader(leader, net, *FOLLOWER_IDS, reported_offset=stale)
    assert offsets(leader) == WRITES_BEFORE_CRASH
    response = await put(net)
    assert response.headers["ETag"] == f'"{hlc_at(leader, WRITES_BEFORE_CRASH + 1)}"'


REPLICA_ID = "r1"
CLOCK_START_MS = 1_700_000_000_000
CLOCK_BEHIND_MS = 10_000
ORDER_WRITES = 50
CLOCK_PATTERN_MS = (0, 0, 1, -5, 2, 2, 0)
WRITES_PER_MS = 2
RESTART_WRITES = 3


class AlwaysAcked:
    async def replicate(self, entry, needed, timeout):
        return True


def solo_replica(tmp_path, now_ms):
    settings = Settings(
        role="shard", shard_id=SHARD_ID, replica_id=REPLICA_ID, replica_role="leader",
        data_dir=tmp_path,
    )  # fmt: skip
    replica = Replica(
        settings, ReplicationLog(tmp_path / LOG_FILE, False), VersionedStore(), HybridClock(now_ms)
    )
    replica.load()
    replica.replicator = AlwaysAcked()
    return replica


async def test_hlc_order_matches_offset_order(tmp_path):
    ticks = iter(
        CLOCK_START_MS + i // WRITES_PER_MS + CLOCK_PATTERN_MS[i % len(CLOCK_PATTERN_MS)]
        for i in range(ORDER_WRITES)
    )
    replica = solo_replica(tmp_path, lambda: next(ticks))
    for i in range(ORDER_WRITES):
        await replica.write("put", TABLE, PK, None, {"n": i}, 1)
    entries = replica.log.read_after(0, ORDER_WRITES)
    assert [e.hlc for e in entries] == sorted(e.hlc for e in entries)
    assert len({e.hlc for e in entries}) == ORDER_WRITES
    assert {e.replica_id for e in entries} == {REPLICA_ID}


async def test_restart_never_reissues_smaller_hlc(tmp_path):
    replica = solo_replica(tmp_path, lambda: CLOCK_START_MS)
    for i in range(RESTART_WRITES):
        await replica.write("put", TABLE, PK, None, {"n": i}, 1)
    old_max = replica.clock.last
    reborn = solo_replica(tmp_path, lambda: CLOCK_START_MS - CLOCK_BEHIND_MS)
    entry, _ = await reborn.write("put", TABLE, PK, None, {"n": RESTART_WRITES}, 1)
    assert entry.hlc > old_max


OLD_HLC = 1_000 << 16
FUTURE_HLC = (CLOCK_START_MS + CLOCK_BEHIND_MS) << 16
SOURCE_REPLICA_ID = "shard-1-r1"
SOURCE_OFFSET = 42
SOURCE_TS = 1.0
W = 2


def entry(hlc=OLD_HLC, op="put", replica_id=SOURCE_REPLICA_ID):
    item = ITEM if op == "put" else None
    return Entry(SOURCE_OFFSET, op, TABLE, PK, None, item, SOURCE_TS, hlc, replica_id)


@pytest.fixture
def leader(tmp_path):
    return solo_replica(tmp_path, lambda: CLOCK_START_MS)


async def test_import_keeps_original_hlc(leader):
    copied, skipped = await leader.import_entries([entry()], W)
    assert (copied, skipped) == (1, 0)
    stored = leader.store.get(TABLE, PK, None)
    assert (stored.hlc, stored.replica_id, stored.ts) == (OLD_HLC, SOURCE_REPLICA_ID, SOURCE_TS)
    assert stored.offset == leader.log.last_offset == 1


async def test_import_skips_older_than_local(leader):
    await leader.write("put", TABLE, PK, None, {"v": "new"}, W)
    assert await leader.import_entries([entry()], W) == (0, 1)
    assert leader.log.last_offset == 1


async def test_import_tombstone_beats_older_put(leader):
    await leader.import_entries([entry()], W)
    assert await leader.import_entries([entry(OLD_HLC + 1, op="delete")], W) == (1, 0)
    assert leader.store.get(TABLE, PK, None).op == "delete"


async def test_import_advances_clock(leader):
    await leader.import_entries([entry(FUTURE_HLC)], W)
    written, _ = await leader.write("put", TABLE, PK, None, ITEM, W)
    assert written.hlc > FUTURE_HLC


async def test_import_quorum_failure_raises(leader):
    leader.replicator = NeverAcked()
    with pytest.raises(QuorumNotReached):
        await leader.import_entries([entry()], W)


async def test_import_replicates_to_followers(cluster):
    net, apps = cluster
    response = await net.client.post(
        f"http://{LEADER_HOST}/internal/import",
        params={"w": N},
        json={"entries": [entry().to_json()]},
    )
    assert response.json() == {"copied": 1, "skipped": 0}
    for fid in FOLLOWER_IDS:
        assert apps[fid].state.replica.store.get(TABLE, PK, None).hlc == OLD_HLC


class NeverAcked:
    async def replicate(self, entry, needed, timeout):
        return False


async def test_import_retry_after_failed_quorum_still_needs_quorum(leader):
    leader.replicator = NeverAcked()
    with pytest.raises(QuorumNotReached):
        await leader.import_entries([entry()], W)
    with pytest.raises(QuorumNotReached):
        await leader.import_entries([entry()], W)
    leader.replicator = AlwaysAcked()
    assert await leader.import_entries([entry()], W) == (0, 1)
    assert leader.log.last_offset == 1


async def import_once(net, w):
    return await net.client.post(
        f"http://{LEADER_HOST}/internal/import",
        params={"w": w},
        json={"entries": [entry().to_json()]},
    )


async def test_import_retry_waits_for_followers_to_hold_entry(cluster):
    net, apps = cluster
    net.down |= {F1_HOST, F2_HOST}
    assert (await import_once(net, W)).status_code == UNAVAILABLE
    net.down = {F1_HOST}
    assert (await import_once(net, N)).status_code == UNAVAILABLE
    net.down.clear()
    retried = await import_once(net, N)
    assert retried.json() == {"copied": 0, "skipped": 1}
    for fid in FOLLOWER_IDS:
        assert apps[fid].state.replica.store.get(TABLE, PK, None).hlc == OLD_HLC
