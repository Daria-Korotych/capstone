from kv.hlc import LOGICAL_BITS, HybridClock, physical_ms

T = 1_700_000_000_000
BACKWARDS_MS = 2000
BIG = (T + 10_000) << LOGICAL_BITS


def test_tick_monotonic_same_ms():
    clock = HybridClock(now_ms=lambda: T)
    base = T << LOGICAL_BITS
    assert [clock.tick() for _ in range(3)] == [base, base + 1, base + 2]


def test_clock_backwards_keeps_hlc_monotonic():
    times = iter([T, T - BACKWARDS_MS])
    clock = HybridClock(now_ms=lambda: next(times))
    first = clock.tick()
    assert clock.tick() > first


def test_observe_moves_forward_only():
    clock = HybridClock(now_ms=lambda: T)
    clock.observe(BIG)
    assert clock.tick() > BIG
    last = clock.last
    clock.observe(1)
    assert clock.last == last


def test_physical_ms():
    assert physical_ms(T << LOGICAL_BITS | 5) == T
