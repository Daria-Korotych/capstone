import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx
from mcp import Client

from kv.opsmcp.server import (
    ACTION_NONE,
    ID_TIME_FORMAT,
    MAX_SERIES,
    PROPOSAL_FIELDS,
    PROPOSAL_SUFFIX,
    STATE_OTHER,
    STATUS_PROPOSED,
    UNTRUSTED_ERROR_PREFIX,
    UNTRUSTED_NOTE,
    build_server,
)

PROM_URL = "http://prom:9090"
GRAFANA_URL = "http://grafana:3000"
QUERY_URL = f"{PROM_URL}/api/v1/query"
RULES_URL = f"{GRAFANA_URL}/api/prometheus/grafana/api/v1/rules"
TOOLS = {"get_alerts", "query_metrics", "shard_sizes", "propose_action"}
AGENT_FILE = Path(__file__).parent.parent / ".claude" / "agents" / "ops.md"
AGENT_TOOLS = [
    "mcp__kv-ops__get_alerts",
    "mcp__kv-ops__query_metrics",
    "mcp__kv-ops__shard_sizes",
    "mcp__kv-ops__propose_action",
]
P99_QUERY = "max(kv_p99)"
P99_VALUE = 0.21
REASONING = "p99 above 150 ms for 2 minutes on one shard"
EVIDENCE = [{"query": P99_QUERY, "value": P99_VALUE}]
SCALE_UP = "scale_up"
SERIES_RETURNED = MAX_SERIES + 7
FIRING_SINCE = "2026-12-15T10:00:00Z"
LATER_SINCE = "2026-12-15T10:05:00Z"
HIGH_P99 = "HighP99"
QUIET_RULE = "ShardDown"
SEVERITY_LABELS = {"severity": "warning"}
RING_SHARDS = 2
SHARD_1, SHARD_2 = "shard-1", "shard-2"
REPLICA_1, REPLICA_2 = "r1", "r2"
ITEMS_1_1, ITEMS_1_2, ITEMS_2_1 = 120, 118, 55
PROM_ERROR = "parse error at char 3"
BAD_REQUEST = 400
UNKNOWN_ACTION = "terminate_all"
RANGE_QUERY = "kv_request_duration_seconds_bucket[7d]"
INSTANT_HINT = "max_over_time"
NO_DATA_QUERY = "kv_missing_metric"
# JSON has no NaN/inf literals; these strings are what pydantic would otherwise coerce.
NON_FINITE_VALUES = ("NaN", "inf", "-Infinity")
NODATA_RULE, NODATA_STATE = "NoTraffic", "nodata"
OCCUPIED_SECONDS = 5
SENTINEL = "existing proposal"
UNAVAILABLE_TEXT = "недоступн"


def prom_vector(*series: tuple[dict, float]) -> dict:
    return {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [{"metric": m, "value": [1765792800.0, str(v)]} for m, v in series],
        },
    }


@pytest.fixture
async def clients():
    async with (
        httpx.AsyncClient(base_url=PROM_URL) as prom,
        httpx.AsyncClient(base_url=GRAFANA_URL) as grafana,
    ):
        yield prom, grafana


@pytest.fixture
def server(clients, tmp_path):
    prom, grafana = clients
    return build_server(prom, grafana, tmp_path)


async def call(server, tool: str, **arguments):
    async with Client(server) as client:
        return await client.call_tool(tool, arguments)


def error_text(result) -> str:
    assert result.is_error
    return result.content[0].text


async def test_server_has_exactly_four_tools(server):
    async with Client(server) as client:
        tools = (await client.list_tools()).tools
    assert {tool.name for tool in tools} == TOOLS
    descriptions = {tool.name: tool.description for tool in tools}
    for name in ("get_alerts", "query_metrics", "shard_sizes"):
        assert UNTRUSTED_NOTE in descriptions[name]
    for tool in tools:
        for name, schema in tool.input_schema.get("properties", {}).items():
            assert schema.get("description"), f"{tool.name}.{name}"


async def test_propose_writes_file_and_executes_nothing(server, tmp_path):
    with respx.mock(assert_all_called=False) as mock:
        result = await call(
            server, "propose_action", action=SCALE_UP, reasoning=REASONING, evidence=EVIDENCE
        )
        none_result = await call(server, "propose_action", action=ACTION_NONE, reasoning=REASONING)
    assert mock.calls.call_count == 0
    assert not result.is_error and not none_result.is_error
    proposal_id = result.structured_content["id"]
    path = Path(result.structured_content["path"])
    assert path.parent == tmp_path
    assert path.name == f"{proposal_id}.json"
    assert proposal_id.endswith(f"-{SCALE_UP}")
    proposal = json.loads(path.read_text())
    assert set(proposal) == set(PROPOSAL_FIELDS)
    assert proposal["status"] == STATUS_PROPOSED
    assert proposal["action"] == SCALE_UP
    assert proposal["reasoning"] == REASONING
    assert proposal["evidence"] == EVIDENCE
    assert proposal["id"] == proposal_id
    assert proposal["created_at"].endswith("Z")


async def test_propose_requires_evidence_for_real_actions(server, tmp_path):
    no_evidence = await call(
        server, "propose_action", action=SCALE_UP, reasoning=REASONING, evidence=[]
    )
    no_reasoning = await call(
        server, "propose_action", action=SCALE_UP, reasoning=" ", evidence=EVIDENCE
    )
    assert error_text(no_evidence)
    assert error_text(no_reasoning)
    assert list(tmp_path.iterdir()) == []


async def test_propose_writes_missing_value_as_null(server):
    evidence = [{"query": NO_DATA_QUERY, "value": None}]
    result = await call(
        server, "propose_action", action=SCALE_UP, reasoning=REASONING, evidence=evidence
    )
    proposal = json.loads(Path(result.structured_content["path"]).read_text())
    assert proposal["evidence"] == evidence


async def test_propose_rejects_non_finite_values(server, tmp_path):
    for value in NON_FINITE_VALUES:
        evidence = [{"query": P99_QUERY, "value": value}]
        result = await call(
            server, "propose_action", action=SCALE_UP, reasoning=REASONING, evidence=evidence
        )
        assert error_text(result)
    assert list(tmp_path.iterdir()) == []


async def test_propose_never_overwrites_an_existing_proposal(server, tmp_path):
    now = datetime.now(UTC)
    occupied = [
        tmp_path / f"{(now + timedelta(seconds=s)).strftime(ID_TIME_FORMAT)}-{SCALE_UP}"
        f"{PROPOSAL_SUFFIX}"
        for s in range(OCCUPIED_SECONDS)
    ]
    for path in occupied:
        path.write_text(SENTINEL)
    result = await call(
        server, "propose_action", action=SCALE_UP, reasoning=REASONING, evidence=EVIDENCE
    )
    assert error_text(result)
    assert all(path.read_text() == SENTINEL for path in occupied)
    assert sorted(tmp_path.iterdir()) == sorted(occupied)


async def test_propose_rejects_unknown_action(server):
    assert (
        await call(server, "propose_action", action=UNKNOWN_ACTION, reasoning=REASONING)
    ).is_error


async def test_query_metrics_truncates_to_50_series(server):
    series = [({"instance": f"i{n}"}, float(n)) for n in range(SERIES_RETURNED)]
    with respx.mock:
        route = respx.get(QUERY_URL).respond(json=prom_vector(*series))
        result = await call(server, "query_metrics", promql=P99_QUERY)
    assert route.calls.last.request.url.params["query"] == P99_QUERY
    assert len(result.structured_content["result"]) == MAX_SERIES
    assert result.structured_content["truncated"] is True


async def test_query_metrics_rejects_range_vectors_and_sets_timeout(server):
    matrix = {
        "status": "success",
        "data": {"resultType": "matrix", "result": [{"metric": {}, "values": [[1, "1"]]}]},
    }
    with respx.mock:
        route = respx.get(QUERY_URL).respond(json=matrix)
        result = await call(server, "query_metrics", promql=RANGE_QUERY)
    assert INSTANT_HINT in error_text(result)
    assert route.calls.last.request.url.params["timeout"]


async def test_query_metrics_passes_prometheus_error(server):
    with respx.mock:
        respx.get(QUERY_URL).respond(
            BAD_REQUEST, json={"status": "error", "errorType": "bad_data", "error": PROM_ERROR}
        )
        result = await call(server, "query_metrics", promql=P99_QUERY)
    assert UNTRUSTED_ERROR_PREFIX + PROM_ERROR in error_text(result)


async def test_unreachable_prometheus_is_a_tool_error(server):
    with respx.mock:
        respx.get(QUERY_URL).mock(side_effect=httpx.ConnectError("refused"))
        result = await call(server, "query_metrics", promql=P99_QUERY)
    assert UNAVAILABLE_TEXT in error_text(result)


async def test_shard_sizes_groups_by_shard_and_replica(server):
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.params["query"] == "kv_ring_shards":
            return httpx.Response(200, json=prom_vector(({}, RING_SHARDS)))
        return httpx.Response(
            200,
            json=prom_vector(
                ({"shard": SHARD_1, "replica": REPLICA_1}, ITEMS_1_1),
                ({"shard": SHARD_1, "replica": REPLICA_2}, ITEMS_1_2),
                ({"shard": SHARD_2, "replica": REPLICA_1}, ITEMS_2_1),
            ),
        )

    with respx.mock:
        respx.get(QUERY_URL).mock(side_effect=answer)
        result = await call(server, "shard_sizes")
    assert result.structured_content == {
        "ring_shards": RING_SHARDS,
        "items": {
            SHARD_1: {REPLICA_1: ITEMS_1_1, REPLICA_2: ITEMS_1_2},
            SHARD_2: {REPLICA_1: ITEMS_2_1},
        },
    }


async def test_get_alerts_maps_grafana_rules(server):
    rules = {
        "status": "success",
        "data": {
            "groups": [
                {
                    "name": "kv",
                    "file": "KV",
                    "rules": [
                        {
                            "name": HIGH_P99,
                            "state": "firing",
                            "health": "ok",
                            "type": "alerting",
                            "labels": SEVERITY_LABELS,
                            "alerts": [
                                {"labels": {}, "state": "Alerting", "activeAt": LATER_SINCE},
                                {"labels": {}, "state": "Alerting", "activeAt": FIRING_SINCE},
                            ],
                        },
                        {
                            "name": NODATA_RULE,
                            "state": NODATA_STATE,
                            "health": "nodata",
                            "type": "alerting",
                            "alerts": [],
                        },
                        {
                            "name": QUIET_RULE,
                            "state": "inactive",
                            "health": "ok",
                            "type": "alerting",
                            "alerts": [],
                        },
                    ],
                }
            ]
        },
    }
    with respx.mock:
        respx.get(RULES_URL).respond(json=rules)
        result = await call(server, "get_alerts")
    assert result.structured_content == {
        "alerts": [
            {"name": HIGH_P99, "state": "firing", "labels": SEVERITY_LABELS, "since": FIRING_SINCE},
            {
                "name": NODATA_RULE,
                "state": STATE_OTHER,
                "raw_state": NODATA_STATE,
                "labels": {},
                "since": None,
            },
            {"name": QUIET_RULE, "state": "normal", "labels": {}, "since": None},
        ]
    }


def agent_tools() -> list[str]:
    _, frontmatter, _ = AGENT_FILE.read_text().split("---", 2)
    fields = dict(line.split(":", 1) for line in frontmatter.strip().splitlines())
    return [tool.strip() for tool in fields["tools"].split(",")]


def test_ops_agent_has_only_ops_mcp_tools():
    assert agent_tools() == AGENT_TOOLS


def test_mcp_config_gives_ops_server_no_kv_token():
    config = json.loads((Path(__file__).parent.parent / ".mcp.json").read_text())
    ops = config["mcpServers"]["kv-ops"]
    assert ops["args"] == ["-m", "kv.opsmcp"]
    assert not any(name.startswith("KV_MCP") for name in ops["env"])
    for server in config["mcpServers"].values():
        for name, value in server["env"].items():
            assert value == f"${{{name}:-}}", name
