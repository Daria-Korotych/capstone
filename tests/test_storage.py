from kv.shard.log import Entry
from kv.storage import InMemoryStore, VersionedStore

TABLE = "t"
PK = "p"
SK = "x"
ITEM = {"v": 1}
MUTATED_VALUE = 2


def test_put_new_returns_true_then_false():
    store = InMemoryStore()
    assert store.put(TABLE, PK, None, ITEM) is True
    assert store.put(TABLE, PK, None, ITEM) is False


def test_get_missing_is_none():
    assert InMemoryStore().get(TABLE, PK, None) is None


def test_delete_missing_is_noop():
    InMemoryStore().delete(TABLE, PK, None)


def test_items_with_and_without_sk_do_not_collide():
    store = InMemoryStore()
    store.put(TABLE, PK, None, {"v": "no-sk"})
    store.put(TABLE, PK, SK, {"v": "sk"})
    assert store.get(TABLE, PK, None) == {"v": "no-sk"}
    assert store.get(TABLE, PK, SK) == {"v": "sk"}
    store.delete(TABLE, PK, None)
    assert not store.exists(TABLE, PK, None)
    assert store.exists(TABLE, PK, SK)


def test_get_returns_copy():
    store = InMemoryStore()
    store.put(TABLE, PK, None, dict(ITEM))
    store.get(TABLE, PK, None)["v"] = MUTATED_VALUE
    assert store.get(TABLE, PK, None) == ITEM


OLDER_OFFSET = 1
OLD_OFFSET = 2
MID_OFFSET = 3
DELETE_OFFSET = 5
STALE_PUT_OFFSET = 4
TS = 1.0


def _entry(offset: int, op: str = "put") -> Entry:
    item = ITEM if op == "put" else None
    return Entry(offset, op, TABLE, PK, SK, item, TS, offset, "")  # type: ignore[arg-type]


def test_newer_version_wins():
    store = VersionedStore()
    assert store.apply(_entry(OLD_OFFSET)) is True
    assert store.apply(_entry(OLDER_OFFSET)) is False
    assert store.get(TABLE, PK, SK).version == OLD_OFFSET


def test_duplicate_is_noop():
    store = VersionedStore()
    assert store.apply(_entry(MID_OFFSET)) is True
    assert store.apply(_entry(MID_OFFSET)) is False


def test_tombstone_hides_item():
    store = VersionedStore()
    store.apply(_entry(OLDER_OFFSET))
    assert store.live_count() == 1
    delete = _entry(OLD_OFFSET, "delete")
    store.apply(delete)
    assert store.get(TABLE, PK, SK) == delete
    assert store.live_count() == 0


def test_old_put_does_not_resurrect():
    store = VersionedStore()
    store.apply(_entry(DELETE_OFFSET, "delete"))
    assert store.apply(_entry(STALE_PUT_OFFSET)) is False
    assert store.get(TABLE, PK, SK).op == "delete"


SCAN_KEYS = [("a", "p1", None), ("a", "p1", "s1"), ("a", "p2", None), ("b", "p0", None)]
SCAN_LIMIT = 2


def _keyed(offset: int, key: tuple[str, str, str | None], op: str = "put") -> Entry:
    table, pk, sk = key
    item = ITEM if op == "put" else None
    return Entry(offset, op, table, pk, sk, item, TS, offset, "")  # type: ignore[arg-type]


def test_scan_orders_by_key_and_starts_strictly_after_cursor():
    store = VersionedStore()
    for offset, key in enumerate(reversed(SCAN_KEYS), 1):
        store.apply(_keyed(offset, key, "delete" if key == SCAN_KEYS[0] else "put"))
    first = store.scan(None, SCAN_LIMIT)
    assert [(e.table, e.pk, e.sk) for e in first] == SCAN_KEYS[:SCAN_LIMIT]
    assert first[0].op == "delete"
    last = first[-1]
    rest = store.scan((last.table, last.pk, last.sk), len(SCAN_KEYS))
    assert [(e.table, e.pk, e.sk) for e in rest] == SCAN_KEYS[SCAN_LIMIT:]


def test_drop_removes_entries_not_kept():
    store = VersionedStore()
    for offset, key in enumerate(SCAN_KEYS, 1):
        store.apply(_keyed(offset, key))
    assert store.drop(lambda e: e.table == "a") == 1
    assert store.get(*SCAN_KEYS[-1]) is None
    assert store.live_count() == len(SCAN_KEYS) - 1
