import pytest

from kv.shard.log import Entry, LogCorruptError, LogGapError, ReplicationLog

BASE_TS = 1000.0
SPECIAL_PK = "a/b?c#d %25 ключ"
LARGE_HLC = 117_767_496_374_157_312
PARTIAL_LINE = b'{"offset": 3, "op'


def make(offset: int, pk: str = "k") -> Entry:
    return Entry(offset, "put", "t", pk, None, {"v": offset}, BASE_TS + offset, offset, "")


def new_log(tmp_path) -> ReplicationLog:
    return ReplicationLog(tmp_path / "log.jsonl", fsync=False)


def test_append_then_reload(tmp_path):
    entries = [make(i) for i in (1, 2, 3)]
    new_log(tmp_path).append(entries)
    log = new_log(tmp_path)
    assert log.load() == entries
    assert log.last_offset == 3
    assert log.last_ts == entries[2].ts


def test_empty_log(tmp_path):
    log = new_log(tmp_path)
    assert log.load() == []
    assert (log.last_offset, log.last_ts) == (0, 0.0)


def test_append_gap_rejected(tmp_path):
    log = new_log(tmp_path)
    log.append([make(1)])
    with pytest.raises(LogGapError) as exc:
        log.append([make(3)])
    assert exc.value.last_offset == 1


def test_append_non_contiguous_batch_rejected(tmp_path):
    with pytest.raises(LogGapError):
        new_log(tmp_path).append([make(1), make(3)])


def test_read_after(tmp_path):
    log = new_log(tmp_path)
    log.append([make(i) for i in range(1, 6)])
    assert [e.offset for e in log.read_after(2)] == [3, 4, 5]
    assert [e.offset for e in log.read_after(2, limit=2)] == [3, 4]
    assert log.read_after(5) == []


def test_load_drops_partial_last_line(tmp_path):
    log = new_log(tmp_path)
    log.append([make(1), make(2)])
    with open(tmp_path / "log.jsonl", "ab") as f:
        f.write(PARTIAL_LINE)
    log = new_log(tmp_path)
    assert len(log.load()) == 2
    assert PARTIAL_LINE not in (tmp_path / "log.jsonl").read_bytes()
    log.append([make(3)])
    assert log.last_offset == 3


def test_special_pk_survives_log(tmp_path):
    new_log(tmp_path).append([make(1, SPECIAL_PK)])
    assert new_log(tmp_path).load()[0].pk == SPECIAL_PK


def test_version_and_json():
    e = Entry(7, "put", "t", "k", None, {"v": 7}, BASE_TS, LARGE_HLC, "r1")
    assert e.to_json()["version"] == LARGE_HLC
    assert Entry.from_json(e.to_json()) == e


def test_m3_entry_without_hlc_loads():
    m3 = {"offset": 4, "op": "put", "table": "t", "pk": "k", "item": {}, "ts": BASE_TS}
    e = Entry.from_json(m3)
    assert (e.hlc, e.replica_id) == (4, "")


MULTIBYTE_PK = "ключ😀"
GARBAGE_LINE = b"not json\n"
WRONG_SHAPE_LINE = b'{"offset": 3}\n'


def test_multibyte_read_after_and_reload(tmp_path):
    log = new_log(tmp_path)
    log.append([make(i, MULTIBYTE_PK) for i in range(1, 6)])
    got = log.read_after(2)
    assert [e.offset for e in got] == [3, 4, 5]
    assert all(e.pk == MULTIBYTE_PK for e in got)
    log = new_log(tmp_path)
    log.append([make(6, MULTIBYTE_PK)])
    assert [e.offset for e in log.read_after(4)] == [5, 6]


def test_mid_log_garbage_raises_and_file_unchanged(tmp_path):
    path = tmp_path / "log.jsonl"
    new_log(tmp_path).append([make(1)])
    good_size = path.stat().st_size
    with open(path, "ab") as f:
        f.write(GARBAGE_LINE + WRONG_SHAPE_LINE)
    before = path.read_bytes()
    with pytest.raises(LogCorruptError, match=str(good_size)):
        new_log(tmp_path)
    assert path.read_bytes() == before


def test_wrong_shape_last_line_is_dropped(tmp_path):
    log = new_log(tmp_path)
    log.append([make(1)])
    with open(tmp_path / "log.jsonl", "ab") as f:
        f.write(WRONG_SHAPE_LINE)
    log = new_log(tmp_path)
    assert log.last_offset == 1
    assert WRONG_SHAPE_LINE not in (tmp_path / "log.jsonl").read_bytes()
