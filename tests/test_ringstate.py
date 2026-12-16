import json

import pytest

from kv.coordinator.ringstate import MigrationNotRunning, MigrationRunning, RingState
from kv.ring import RING_KEY_SEPARATOR, EmptyRingError, HashRing
from kv.settings import DEFAULT_VNODES

VNODES = DEFAULT_VNODES
RING_FILE = "ring.json"
SHARD_1, SHARD_2 = "shard-1", "shard-2"
ONE = (SHARD_1,)
TWO = (SHARD_1, SHARD_2)
KEY = f"users{RING_KEY_SEPARATOR}k"
SAMPLE_KEYS = [f"users{RING_KEY_SEPARATOR}u{i}" for i in range(100)]
ERROR = "no alive leader for shard-2"
COPIED, SKIPPED, TOTAL = 3, 2, 5


class DiskFull(OSError):
    pass


def failing_save(*_args, **_kwargs):
    raise DiskFull


def ring_at(tmp_path, initial=ONE) -> RingState:
    return RingState(tmp_path / RING_FILE, initial, VNODES)


def test_initial_shards_used_when_no_file(tmp_path):
    ring = ring_at(tmp_path)
    assert ring.shards == ONE and ring.previous is None
    assert ring.owner(KEY) == SHARD_1
    assert ring.status.state == "idle"
    assert not (tmp_path / RING_FILE).exists()


def test_empty_ring_raises(tmp_path):
    with pytest.raises(EmptyRingError):
        ring_at(tmp_path, ()).owner(KEY)


def test_begin_keeps_previous_and_persists(tmp_path):
    ring = ring_at(tmp_path)
    ring.begin(TWO)
    again = ring_at(tmp_path)  # file wins over initial
    assert again.shards == TWO and again.previous == ONE
    assert again.status.state == "running"
    assert again.status.started_at is not None


def test_owner_follows_new_ring_previous_owner_old(tmp_path):
    ring = ring_at(tmp_path)
    ring.begin(TWO)
    expected = HashRing(VNODES)
    for shard in TWO:
        expected.add(shard)
    assert all(ring.owner(k) == expected.node_for(k) for k in SAMPLE_KEYS)
    assert all(ring.previous_owner(k) == SHARD_1 for k in SAMPLE_KEYS)


def test_begin_while_running_raises(tmp_path):
    ring = ring_at(tmp_path)
    ring.begin(TWO)
    with pytest.raises(MigrationRunning):
        ring.begin(ONE)
    assert ring.shards == TWO and ring.previous == ONE


def test_begin_resets_counters(tmp_path):
    ring = ring_at(tmp_path)
    ring.begin(TWO)
    ring.count(copied=COPIED, skipped=SKIPPED, total=TOTAL)
    ring.fail(ERROR)
    ring.begin(TWO)
    status = ring.status
    assert (status.copied, status.skipped, status.total, status.error) == (0, 0, 0, None)


def test_count_accumulates_in_memory_only(tmp_path):
    ring = ring_at(tmp_path)
    ring.begin(TWO)
    ring.count(copied=COPIED, total=TOTAL)
    ring.count(skipped=SKIPPED)
    status = ring.status
    assert (status.copied, status.skipped, status.total) == (COPIED, SKIPPED, TOTAL)
    assert ring_at(tmp_path).status.copied == 0


def test_status_is_a_copy(tmp_path):
    ring = ring_at(tmp_path)
    ring.status.copied = COPIED
    assert ring.status.copied == 0


def test_finish_drops_previous(tmp_path):
    ring = ring_at(tmp_path)
    ring.begin(TWO)
    ring.finish()
    again = ring_at(tmp_path)
    assert again.previous is None and again.shards == TWO
    assert again.status.state == "idle"
    assert again.status.finished_at is not None


def test_fail_keeps_previous(tmp_path):
    ring = ring_at(tmp_path)
    ring.begin(TWO)
    ring.fail(ERROR)
    again = ring_at(tmp_path)
    assert again.status.state == "failed" and again.status.error == ERROR
    assert again.previous == ONE
    assert again.status.finished_at is not None


def test_retry_after_failure_keeps_unmigrated_previous(tmp_path):
    ring = ring_at(tmp_path, TWO)
    ring.begin(ONE)
    ring.fail(ERROR)
    ring.begin(ONE)  # shard-2 still holds keys that were never copied off it
    assert ring.status.state == "running"
    assert ring.previous == TWO and ring.shards == ONE


@pytest.mark.parametrize(("start", "failed"), [(ONE, TWO), (TWO, ONE)])
def test_changed_set_after_failure_drains_the_failed_set(tmp_path, start, failed):
    ring = ring_at(tmp_path, start)
    ring.begin(failed)
    ring.fail(ERROR)
    ring.begin(start)  # writes have gone to `failed` since it took over
    assert ring.previous == failed and ring.shards == start


def test_reordered_set_after_failure_is_a_retry(tmp_path):
    ring = ring_at(tmp_path)
    ring.begin(TWO)
    ring.fail(ERROR)
    ring.begin(TWO[::-1])
    assert ring.previous == ONE


def test_previous_owner_none_when_idle(tmp_path):
    assert ring_at(tmp_path).previous_owner(KEY) is None


def test_to_json_shape(tmp_path):
    ring = ring_at(tmp_path)
    ring.begin(TWO)
    body = ring.to_json()
    assert body["shards"] == list(TWO) and body["previous"] == list(ONE)
    assert set(body["migration"]) == {
        "state",
        "copied",
        "skipped",
        "total",
        "started_at",
        "finished_at",
        "error",
    }
    assert json.loads((tmp_path / RING_FILE).read_text()) == body


@pytest.mark.parametrize("transition", ["begin", "finish"])
def test_failed_save_leaves_memory_unchanged(tmp_path, monkeypatch, transition):
    ring = ring_at(tmp_path)
    if transition != "begin":
        ring.begin(TWO)
    before = (ring.shards, ring.previous, ring.status, ring.owner(KEY), ring.previous_owner(KEY))
    monkeypatch.setattr(RingState, "_save", failing_save)
    actions = {
        "begin": lambda: ring.begin(TWO),
        "finish": ring.finish,
    }
    with pytest.raises(DiskFull):
        actions[transition]()
    after = (ring.shards, ring.previous, ring.status, ring.owner(KEY), ring.previous_owner(KEY))
    assert after == before


def test_fail_takes_effect_in_memory_when_the_disk_write_fails(tmp_path, monkeypatch):
    ring = ring_at(tmp_path)
    ring.begin(TWO)
    monkeypatch.setattr(RingState, "_save", failing_save)
    ring.fail(ERROR)
    assert ring.status.state == "failed" and ring.status.error == ERROR
    assert ring.previous == ONE
    assert ring_at(tmp_path).status.state == "running"  # a restart resumes the migration


def test_finish_when_idle_raises(tmp_path):
    with pytest.raises(MigrationNotRunning):
        ring_at(tmp_path).finish()


def test_fail_when_not_running_raises(tmp_path):
    ring = ring_at(tmp_path)
    with pytest.raises(MigrationNotRunning):
        ring.fail(ERROR)
    ring.begin(TWO)
    ring.fail(ERROR)
    with pytest.raises(MigrationNotRunning):
        ring.fail(ERROR)
    with pytest.raises(MigrationNotRunning):
        ring.finish()
