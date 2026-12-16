import json
import os
import subprocess
import sys

import httpx
import pytest
import respx

from kv.autoscaler import approve as approve_module
from kv.autoscaler.approve import (
    STATUS_EXECUTED,
    STATUS_EXECUTING,
    STATUS_FAILED,
    STATUS_REJECTED,
    approve,
    check_evidence,
)

PROM_URL = "http://prom:9090"
QUERY_PATH = "/api/v1/query"
QUERY = "kv_ring_shards"
QUOTED = 100.0
WITHIN_20_PERCENT = "119"
OVER_20_PERCENT = "121"
PROPOSAL_ID = "20260101T000000Z-scale_up"
FAILED_EXIT = 3
USER = "tester"
# Cursor up + erase line, carriage return, C1 CSI, bidi override, and a forged extra line.
HIDE = "\x1b[1A\x1b[2K\r\x9b2K\u202e\nup"
HIDE_ESCAPED = r"\x1b[1A\x1b[2K\r\x9b2K\u202e\nup"


def vector(*values: str) -> dict:
    result = [{"value": [0, v]} for v in values]
    return {"status": "success", "data": {"resultType": "vector", "result": result}}


def write_proposal(
    directory,
    action="scale_up",
    status="proposed",
    value=QUOTED,
    reasoning="p99 is high",
    query=QUERY,
) -> None:
    proposal = {
        "id": PROPOSAL_ID,
        "created_at": "2026-01-01T00:00:00Z",
        "action": action,
        "reasoning": reasoning,
        "evidence": [{"query": query, "value": value}],
        "status": status,
    }
    (directory / f"{PROPOSAL_ID}.json").write_text(json.dumps(proposal))


def stored(directory) -> dict:
    return json.loads((directory / f"{PROPOSAL_ID}.json").read_text())


class Runner:
    def __init__(self, code: int = 0) -> None:
        self.code, self.calls = code, []

    def __call__(self, argv, **_):
        self.calls.append(argv)
        return subprocess.CompletedProcess(argv, self.code)


@pytest.fixture
def prom():
    with respx.mock(base_url=PROM_URL, assert_all_called=False) as mock:
        mock.get(QUERY_PATH).respond(json=vector(str(QUOTED)))
        yield mock, httpx.Client(base_url=PROM_URL)


def run_approve(tmp_path, prom_client, answer, runner):
    return approve(PROPOSAL_ID, lambda _: answer, runner, prom_client, tmp_path)


@pytest.mark.parametrize(
    ("live", "mismatch"), [(WITHIN_20_PERCENT, False), (OVER_20_PERCENT, True)]
)
def test_mismatch_flagged_when_live_differs_over_20_percent(prom, live, mismatch):
    mock, client = prom
    mock.get(QUERY_PATH).respond(json=vector(live))
    assert check_evidence(client, [{"query": QUERY, "value": QUOTED}]) == [
        (QUERY, QUOTED, float(live), mismatch)
    ]


def test_null_handling_and_vector_max_and_errors(prom):
    mock, client = prom
    empty = {"status": "success", "data": {"resultType": "vector", "result": []}}
    mock.get(QUERY_PATH).respond(json=empty)
    assert check_evidence(client, [{"query": QUERY, "value": None}])[0][3] is False
    assert check_evidence(client, [{"query": QUERY, "value": QUOTED}])[0][3] is True
    mock.get(QUERY_PATH).respond(json=vector("NaN"))
    assert check_evidence(client, [{"query": QUERY, "value": None}])[0][3] is False
    mock.get(QUERY_PATH).respond(json=vector("1", "100"))
    assert check_evidence(client, [{"query": QUERY, "value": QUOTED}])[0][2] == QUOTED
    mock.get(QUERY_PATH).respond(500)
    assert check_evidence(client, [{"query": QUERY, "value": QUOTED}]) == [
        (QUERY, QUOTED, None, True)
    ]
    mock.get(QUERY_PATH).respond(json=vector("1"))
    assert check_evidence(client, [{"query": QUERY, "value": None}])[0][3] is True


def test_executed_proposal_cannot_be_approved_again(tmp_path, prom):
    write_proposal(tmp_path, status=STATUS_EXECUTED)
    runner = Runner()
    assert run_approve(tmp_path, prom[1], "y", runner) == 1
    assert runner.calls == []


@pytest.mark.parametrize(("code", "status"), [(0, STATUS_EXECUTED), (FAILED_EXIT, STATUS_FAILED)])
def test_yes_runs_autoscaler_do_and_records(tmp_path, prom, monkeypatch, code, status):
    monkeypatch.setenv("USER", USER)
    write_proposal(tmp_path)
    runner = Runner(code)
    assert run_approve(tmp_path, prom[1], "y", runner) == code
    assert runner.calls[0][1:] == ["-m", "kv.autoscaler", "--do", "scale_up"]
    saved = stored(tmp_path)
    assert (saved["status"], saved["result"], saved["approved_by"]) == (status, code, USER)
    assert saved["executed_at"]
    assert os.listdir(tmp_path) == [f"{PROPOSAL_ID}.json"]


def test_no_marks_rejected_and_runs_nothing(tmp_path, prom):
    write_proposal(tmp_path)
    runner = Runner()
    run_approve(tmp_path, prom[1], "n", runner)
    assert runner.calls == []
    assert stored(tmp_path)["status"] == STATUS_REJECTED


def test_none_action_is_never_executed(tmp_path, prom):
    write_proposal(tmp_path, action="none")
    runner = Runner()
    assert run_approve(tmp_path, prom[1], "y", runner) == 0
    assert runner.calls == []
    assert stored(tmp_path)["status"] == "proposed"


def test_mismatch_is_printed(tmp_path, prom, capsys):
    prom[0].get(QUERY_PATH).respond(json=vector(OVER_20_PERCENT))
    write_proposal(tmp_path)
    run_approve(tmp_path, prom[1], "n", Runner())
    assert "MISMATCH" in capsys.readouterr().out


@pytest.mark.parametrize("live_status", [200, 500])  # 500 also prints "query failed"
def test_control_characters_in_a_proposal_are_escaped(tmp_path, prom, capsys, live_status):
    prom[0].get(QUERY_PATH).respond(live_status, json=vector(OVER_20_PERCENT))
    write_proposal(tmp_path, action=f"none{HIDE}", reasoning=f"fine{HIDE}", query=f"{QUERY}{HIDE}")
    run_approve(tmp_path, prom[1], "n", Runner())
    out = capsys.readouterr().out
    assert all(line.isprintable() for line in out.split("\n"))
    assert f"fine{HIDE_ESCAPED}" in out and f"{QUERY}{HIDE_ESCAPED}: quoted" in out
    assert "MISMATCH" in out


def test_control_characters_in_a_status_are_escaped(tmp_path, prom, capsys):
    write_proposal(tmp_path, status=f"executed{HIDE}")
    assert run_approve(tmp_path, prom[1], "y", Runner()) == 1
    assert f"executed{HIDE_ESCAPED}" in capsys.readouterr().out


@pytest.mark.parametrize("interrupt", [EOFError, KeyboardInterrupt])
def test_interrupted_prompt_rejects_and_runs_nothing(tmp_path, prom, interrupt):
    write_proposal(tmp_path)
    runner = Runner()

    def interrupted(_):
        raise interrupt

    assert approve(PROPOSAL_ID, interrupted, runner, prom[1], tmp_path) == 0
    assert runner.calls == []
    assert stored(tmp_path)["status"] == STATUS_REJECTED


def test_main_without_prom_url_exits_cleanly(monkeypatch, capsys):
    monkeypatch.delenv("KV_PROM_URL", raising=False)
    monkeypatch.setattr(sys, "argv", ["approve", PROPOSAL_ID])
    with pytest.raises(SystemExit) as exit_info:
        approve_module.main()
    assert exit_info.value.code == "KV_PROM_URL must be set"
    assert capsys.readouterr().out == ""


def test_exactly_20_percent_is_not_a_mismatch(prom):
    mock, client = prom
    mock.get(QUERY_PATH).respond(json=vector("12"))
    assert check_evidence(client, [{"query": QUERY, "value": 10.0}])[0][3] is False


def test_file_is_executing_while_run_and_refused_then(tmp_path, prom):
    write_proposal(tmp_path)
    seen = []

    def run(argv, **_):
        seen.append(stored(tmp_path)["status"])
        assert run_approve(tmp_path, prom[1], "y", Runner()) == 1
        return subprocess.CompletedProcess(argv, 0)

    run_approve(tmp_path, prom[1], "y", run)
    assert seen == [STATUS_EXECUTING]


def test_save_removes_temp_file_when_dump_fails(tmp_path):
    path = tmp_path / "p.json"
    path.write_text("{}")
    with pytest.raises(ValueError):
        approve_module.save(path, {"x": float("nan")})
    assert os.listdir(tmp_path) == ["p.json"]
    assert path.read_text() == "{}"
