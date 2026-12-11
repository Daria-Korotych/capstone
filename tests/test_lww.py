from kv.hlc import LOGICAL_BITS
from kv.lww import lww
from kv.shard.log import Entry

T = 1_700_000_000_000
SKEW_MS = 2000
OFFSET = 1


def entry(hlc: int, replica_id: str = "r1", op: str = "put") -> Entry:
    item = {"v": hlc} if op == "put" else None
    return Entry(OFFSET, op, "t", "k", None, item, 0.0, hlc, replica_id)  # type: ignore[arg-type]


def test_lww_newer_hlc_wins():
    assert lww(entry(5), entry(9)).hlc == 9
    assert lww(entry(9), entry(5)).hlc == 9


def test_lww_equal_hlc_larger_replica_id_wins():
    assert lww(entry(5, "r1"), entry(5, "r2")).replica_id == "r2"
    assert lww(entry(5, "r2"), entry(5, "r1")).replica_id == "r2"


def test_lww_tombstone_with_larger_hlc_wins():
    assert lww(entry(5), entry(9, op="delete")).op == "delete"


def test_lww_m5_slow_clock_loses():
    # Written later in real time, but its leader's clock runs SKEW_MS behind.
    fast = entry(T << LOGICAL_BITS, "shard-1/r1")
    slow = entry((T - SKEW_MS) << LOGICAL_BITS, "shard-2/r1")
    assert lww(fast, slow) is fast
    assert lww(slow, fast) is fast
