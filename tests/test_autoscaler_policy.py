from kv.autoscaler.policy import Policy, Thresholds

HIGH_MS, MID_MS, LOW_MS = 200.0, 100.0, 50.0
ONE, TWO = 1, 2
T = Thresholds()


def test_up_after_two_minutes_above_threshold():
    p = Policy(Thresholds())
    assert p.decide(0, HIGH_MS, shards=ONE, migrating=False) is None
    assert p.decide(T.up_for_s - 1, HIGH_MS, ONE, False) is None
    assert p.decide(T.up_for_s, HIGH_MS, ONE, False) == "scale_up"


def test_window_resets_when_p99_dips():
    p = Policy(T)
    dip_at, back_at = 60, 130
    assert p.decide(0, HIGH_MS, ONE, False) is None
    assert p.decide(dip_at, MID_MS, ONE, False) is None
    assert p.decide(back_at, HIGH_MS, ONE, False) is None
    assert p.decide(back_at + T.up_for_s - 1, HIGH_MS, ONE, False) is None
    assert p.decide(back_at + T.up_for_s, HIGH_MS, ONE, False) == "scale_up"


def test_down_after_ten_minutes_below_or_no_data():
    p = Policy(T)
    assert p.decide(0, LOW_MS, TWO, False) is None
    assert p.decide(T.down_for_s / 2, None, TWO, False) is None
    assert p.decide(T.down_for_s - 1, LOW_MS, TWO, False) is None
    assert p.decide(T.down_for_s, None, TWO, False) == "scale_down"


def test_no_action_while_migrating():
    p = Policy(T)
    p.decide(0, HIGH_MS, ONE, False)
    assert p.decide(T.up_for_s, HIGH_MS, ONE, migrating=True) is None


def test_cooldown_counts_from_done():
    p = Policy(T)
    done_at = 1000.0
    p.decide(0, HIGH_MS, ONE, False)
    p.done(done_at)
    assert p.decide(done_at + T.cooldown_s - 1, HIGH_MS, ONE, False) is None
    assert p.decide(done_at + T.cooldown_s, HIGH_MS, ONE, False) == "scale_up"


def test_never_above_max_or_below_min():
    p = Policy(T)
    late = T.down_for_s + T.up_for_s
    p.decide(0, HIGH_MS, TWO, False)
    assert p.decide(late, HIGH_MS, TWO, False) is None
    q = Policy(T)
    q.decide(0, LOW_MS, ONE, False)
    assert q.decide(late, LOW_MS, ONE, False) is None


def test_window_resets_when_shard_count_changes():
    p = Policy(T)
    p.decide(0, LOW_MS, ONE, False)
    changed_at = T.down_for_s + 1  # e.g. a manual --do scale_up while the loop runs
    assert p.decide(changed_at, LOW_MS, TWO, False) is None
    restart = changed_at + T.cooldown_s
    assert p.decide(restart, LOW_MS, TWO, False) is None
    assert p.decide(changed_at + T.down_for_s - 1, LOW_MS, TWO, False) is None
    assert p.decide(changed_at + T.down_for_s, LOW_MS, TWO, False) == "scale_down"


def test_window_resets_while_migrating():
    p = Policy(T)
    end = T.up_for_s
    p.decide(0, HIGH_MS, ONE, False)
    assert p.decide(end, HIGH_MS, ONE, migrating=True) is None
    assert p.decide(end + 1, HIGH_MS, ONE, False) is None
    assert p.decide(end + 1 + T.up_for_s, HIGH_MS, ONE, False) == "scale_up"


def test_reset_clears_windows():
    p = Policy(T)
    gap_end = T.down_for_s
    p.decide(0, LOW_MS, TWO, False)
    p.reset()
    assert p.decide(gap_end, LOW_MS, TWO, False) is None
    assert p.decide(gap_end + T.down_for_s, LOW_MS, TWO, False) == "scale_down"


def test_shard_change_starts_cooldown():
    t = Thresholds(down_for_s=0)
    p = Policy(t)
    changed_at = 10.0
    p.decide(0, LOW_MS, ONE, False)
    assert p.decide(changed_at, LOW_MS, TWO, False) is None
    assert p.decide(changed_at + t.cooldown_s - 1, LOW_MS, TWO, False) is None
    assert p.decide(changed_at + t.cooldown_s, LOW_MS, TWO, False) == "scale_down"
