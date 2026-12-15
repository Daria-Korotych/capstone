import fcntl
import json
import math

import httpx
import pytest
import respx
from test_monitoring_config import P99_EXPR_SUFFIX, P99_RULE, alert_rules, rule_query

from kv.autoscaler import __main__ as cli
from kv.autoscaler.actions import ActionFailed
from kv.autoscaler.policy import Policy, Thresholds
from kv.autoscaler.prom import P99_QUERY, p99_ms

PROM_URL = "http://prom:9090"
KV_URL = "http://coord:8000"
QUERY_PATH = "/api/v1/query"
P99_S = 0.2
MS_PER_S = 1000
LOCKED_EXIT = 2
INSTANT = Thresholds(up_for_s=0)
SHARD_1 = "shard-1"


def vector(value: str) -> dict:
    return {
        "status": "success",
        "data": {"resultType": "vector", "result": [{"value": [0, value]}]},
    }


EMPTY = {"status": "success", "data": {"resultType": "vector", "result": []}}


class FakeActions:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[str] = []
        self.fail = fail

    def scale_up(self) -> None:
        self.calls.append("scale_up")
        if self.fail:
            raise ActionFailed("shard-2 not ready")


@pytest.fixture
def prom():
    with respx.mock(base_url=PROM_URL) as mock, httpx.Client(base_url=PROM_URL) as client:
        yield mock, client


@pytest.fixture
def kv():
    with (
        respx.mock(base_url=KV_URL, assert_all_called=False) as mock,
        httpx.Client(base_url=KV_URL) as client,
    ):
        mock.get("/health").respond(json={"status": "ok", "ring": [SHARD_1]})
        mock.get("/ring").respond(json={"shards": [SHARD_1], "migration": {"state": "idle"}})
        yield client


def test_p99_query_is_the_alert_expression():
    rule = next(r for r in alert_rules() if r["title"] == P99_RULE)
    inner = rule_query(rule)["model"]["expr"].removesuffix(P99_EXPR_SUFFIX)
    assert P99_QUERY == f"max({inner})"


def test_p99_none_on_empty_result(prom):
    mock, client = prom
    mock.get(QUERY_PATH, params={"query": P99_QUERY}).respond(json=EMPTY)
    assert p99_ms(client) is None


def test_p99_none_on_nan(prom):
    mock, client = prom
    mock.get(QUERY_PATH).respond(json=vector("NaN"))
    assert p99_ms(client) is None


def test_p99_in_milliseconds(prom):
    mock, client = prom
    mock.get(QUERY_PATH).respond(json=vector(str(P99_S)))
    assert math.isclose(p99_ms(client), P99_S * MS_PER_S)


def hold(path):
    f = open(path, "w")  # noqa: SIM115 - held until the test closes it
    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return f


def test_loop_skips_tick_when_lock_held(tmp_path, prom, kv):
    mock, prom_client = prom
    mock.get(QUERY_PATH).respond(json=vector(str(P99_S)))
    lock = tmp_path / "autoscaler.lock"
    actions, logged = FakeActions(), []
    with hold(lock):
        go_on = cli.tick(Policy(INSTANT), kv, prom_client, actions, lock, logged.append)
    assert go_on
    assert actions.calls == []
    assert logged[-1]["result"] == cli.SKIPPED


def test_loop_stops_after_failed_action(tmp_path, prom, kv):
    mock, prom_client = prom
    mock.get(QUERY_PATH).respond(json=vector(str(P99_S)))
    actions, logged = FakeActions(fail=True), []
    go_on = cli.tick(
        Policy(INSTANT), kv, prom_client, actions, tmp_path / "autoscaler.lock", logged.append
    )
    assert not go_on
    entry = logged[-1]
    assert entry["action"] == "scale_up"
    assert entry["result"] == cli.FAILED
    assert "shard-2 not ready" in entry["reason"]
    assert entry["p99_ms"] == pytest.approx(P99_S * MS_PER_S)
    assert entry["shards"] == 1


def test_do_exits_2_when_lock_held(tmp_path, monkeypatch):
    lock, log_file = tmp_path / "autoscaler.lock", tmp_path / "log.jsonl"
    actions = FakeActions()
    monkeypatch.setattr(cli, "connect", lambda args: (None, None, actions))
    with hold(lock), pytest.raises(SystemExit) as exit_:
        cli.main(["--do", "scale_up", "--lock-file", str(lock), "--log-file", str(log_file)])
    assert exit_.value.code == LOCKED_EXIT
    assert actions.calls == []
    assert json.loads(log_file.read_text().splitlines()[-1])["result"] == cli.SKIPPED


SERVER_ERROR = 500
HIGH_MS = 200.0
ONE_SHARD = 1


def test_prometheus_error_skips_tick_and_resets_windows(tmp_path, prom, kv):
    mock, prom_client = prom
    mock.get(QUERY_PATH).respond(SERVER_ERROR)
    t = Thresholds()
    policy, actions, logged = Policy(t), FakeActions(), []
    policy.decide(0, HIGH_MS, ONE_SHARD, False)
    go_on = cli.tick(
        policy, kv, prom_client, actions, tmp_path / "autoscaler.lock", logged.append, lambda: 1.0
    )
    assert go_on
    assert logged[-1]["result"] == cli.ERROR
    assert mock.calls.call_count == 1  # an HTTP status error is not transient: no retry
    assert policy.decide(t.up_for_s, HIGH_MS, ONE_SHARD, False) is None


def test_loop_stops_on_failed_migration(tmp_path, prom):
    mock, prom_client = prom
    mock.get(QUERY_PATH).respond(json=vector(str(P99_S)))
    failed = {"shards": [SHARD_1], "migration": {"state": "failed", "error": "leader down"}}
    actions, logged = FakeActions(), []
    with (
        respx.mock(base_url=KV_URL) as kv_mock,
        httpx.Client(base_url=KV_URL) as kv_client,
    ):
        kv_mock.get("/health").respond(json={"status": "ok", "ring": [SHARD_1]})
        kv_mock.get("/ring").respond(json=failed)
        go_on = cli.tick(
            Policy(INSTANT), kv_client, prom_client, actions, tmp_path / "lock", logged.append
        )
    assert not go_on
    assert actions.calls == []
    assert len(logged) == 1
    assert logged[0]["result"] == cli.ERROR
    assert "leader down" in logged[0]["reason"]


def test_migration_timeout_flag_defaults_to_constant():
    args = cli.parse(["--loop"])
    assert args.migration_timeout_s == cli.MIGRATION_TIMEOUT_S
    assert args.ready_timeout_s < args.migration_timeout_s


def test_transient_observe_error_is_retried_without_reset(tmp_path, prom, kv):
    mock, prom_client = prom
    mock.get(QUERY_PATH).side_effect = [
        httpx.ConnectTimeout("timed out"),
        httpx.Response(200, json=vector(str(P99_S))),
    ]
    t = Thresholds()
    policy, actions, logged, pauses = Policy(t), FakeActions(), [], []
    policy.decide(0, HIGH_MS, ONE_SHARD, False)
    go_on = cli.tick(
        policy,
        kv,
        prom_client,
        actions,
        tmp_path / "autoscaler.lock",
        logged.append,
        lambda: t.up_for_s,
        sleep=pauses.append,
    )
    assert go_on
    assert actions.calls == ["scale_up"]  # the window kept counting across the retry
    assert pauses == [cli.OBSERVE_RETRY_S]


def test_observe_fails_after_all_attempts_and_resets(tmp_path, prom, kv):
    mock, prom_client = prom
    mock.get(QUERY_PATH).side_effect = httpx.ConnectTimeout("timed out")
    t = Thresholds()
    policy, actions, logged, pauses = Policy(t), FakeActions(), [], []
    policy.decide(0, HIGH_MS, ONE_SHARD, False)
    go_on = cli.tick(
        policy,
        kv,
        prom_client,
        actions,
        tmp_path / "autoscaler.lock",
        logged.append,
        lambda: t.up_for_s,
        sleep=pauses.append,
    )
    assert go_on
    assert mock.calls.call_count == cli.OBSERVE_ATTEMPTS
    assert len(pauses) == cli.OBSERVE_ATTEMPTS - 1
    assert logged[-1]["result"] == cli.ERROR
    assert actions.calls == []
    assert policy.decide(t.up_for_s, HIGH_MS, ONE_SHARD, False) is None
