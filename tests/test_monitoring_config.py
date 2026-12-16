import json
import re
from pathlib import Path

import yaml
from prometheus_client import CollectorRegistry

from kv.obs.metrics import CoordinatorMetrics, RegistryCollector, ReplicaMetrics
from kv.storage import VersionedStore

MONITORING = Path(__file__).resolve().parent.parent / "monitoring"
DATASOURCE_FILE = MONITORING / "grafana/provisioning/datasources/prometheus.yml"
RULES_FILE = MONITORING / "grafana/provisioning/alerting/rules.yml"
DASHBOARD_FILE = MONITORING / "grafana/dashboards/kv-cluster.json"
EXPECTED_RULES = {
    "ReplicaDown": ("15s", "kv_replica_up == 0"),
    "HighP99": (
        "2m",
        "histogram_quantile(0.99, sum by (op, le) (rate(kv_request_duration_seconds_bucket[1m])))"
        " > 0.15",
    ),
    "ReplicationLagHigh": ("1m", "kv_replica_lag_seconds > 5 and kv_replica_up == 1"),
}
LATENCY_PANEL, ERROR_PANEL, LAG_PANEL, SCALING_PANEL = 2, 4, 5, 7
SLO_BY_PANEL = {LATENCY_PANEL: 0.15, SCALING_PANEL: 0.15, ERROR_PANEL: 0.005, LAG_PANEL: 5}
QUERY_REF = "A"
EXPR_DATASOURCE = "__expr__"
PANEL_COUNT = 8
P99_RULE = "HighP99"
SHARDS_REF, MIGRATION_REF = "B", "C"
MIGRATION_PANEL = 8
MIGRATION_RATE_FUNCTIONS = ("increase(", "rate(")
SLO_LATENCY_S = 0.15
P99_EXPR_SUFFIX = f" > {SLO_LATENCY_S}"
SLO_ERROR_RATE = 0.005
SLO_LAG_S = 5
COUNTER_SUFFIX = "_total"
HISTOGRAM_SERIES = "(_bucket|_sum|_count)?"
RECORDS_REF = "B"
LEFT_AXIS, RIGHT_AXIS = "left", "right"
# uPlot pads a flat-zero range to 0..100; a soft max of twice the SLO keeps the line in view.
SLO_HEADROOM = 2


class NoReplicas:
    def views(self) -> list:
        return []


def registered_metric_names() -> set[str]:
    registry = CollectorRegistry()
    CoordinatorMetrics(registry)
    ReplicaMetrics(registry, "shard-1", "r1").track_items(VersionedStore())
    registry.register(RegistryCollector(NoReplicas()))
    names = set()
    for family in registry.collect():
        # prometheus_client strips "_total" from a counter's family name.
        names.add(family.name + COUNTER_SUFFIX if family.type == "counter" else family.name)
    return names


def alert_rules() -> list[dict]:
    groups = yaml.safe_load(RULES_FILE.read_text())["groups"]
    return [rule for group in groups for rule in group["rules"]]


def rule_query(rule: dict) -> dict:
    return next(q for q in rule["data"] if q["refId"] == QUERY_REF)


def dashboard() -> dict:
    return json.loads(DASHBOARD_FILE.read_text())


def provisioned_uid() -> str:
    return yaml.safe_load(DATASOURCE_FILE.read_text())["datasources"][0]["uid"]


def panel_thresholds(panel: dict) -> set[float]:
    """Threshold values of one panel: field defaults plus per-series overrides."""
    found = []
    defaults = panel["fieldConfig"]["defaults"]
    found.append(defaults.get("thresholds"))
    for override in panel["fieldConfig"]["overrides"]:
        found.extend(p["value"] for p in override["properties"] if p["id"] == "thresholds")
    return {
        step["value"]
        for item in found
        if item
        for step in item["steps"]
        if step["value"] is not None
    }


def test_three_alert_rules():
    rules = {
        rule["title"]: (rule["for"], rule_query(rule)["model"]["expr"]) for rule in alert_rules()
    }
    assert rules == EXPECTED_RULES


def test_rules_and_panels_use_the_provisioned_datasource():
    uid = provisioned_uid()
    for rule in alert_rules():
        assert rule_query(rule)["datasourceUid"] == uid
        assert all(q["datasourceUid"] in (uid, EXPR_DATASOURCE) for q in rule["data"])
    for panel in dashboard()["panels"]:
        assert panel["datasource"]["uid"] == uid
        assert all(target["datasource"]["uid"] == uid for target in panel["targets"])


def test_every_metric_is_used():
    exprs = [rule_query(rule)["model"]["expr"] for rule in alert_rules()]
    exprs += [t["expr"] for panel in dashboard()["panels"] for t in panel["targets"]]
    used = "\n".join(exprs)
    unused = {
        n
        for n in registered_metric_names()
        if not re.search(rf"\b{n}(_bucket|_sum|_count)?\b", used)
    }
    assert not unused


def test_dashboard_has_eight_panels_and_slo_lines():
    panels = {panel["id"]: panel for panel in dashboard()["panels"]}
    assert len(panels) == PANEL_COUNT
    for panel_id, slo in SLO_BY_PANEL.items():
        assert slo in panel_thresholds(panels[panel_id])


def test_error_panel_slo_applies_only_to_the_error_rate_series():
    panel = next(p for p in dashboard()["panels"] if p["id"] == ERROR_PANEL)
    defaults = panel["fieldConfig"]["defaults"]
    assert "thresholds" not in defaults
    assert defaults["unit"] != "percentunit"
    [override] = [
        o
        for o in panel["fieldConfig"]["overrides"]
        if SLO_ERROR_RATE in panel_thresholds({"fieldConfig": {"defaults": {}, "overrides": [o]}})
    ]
    assert override["matcher"]["options"] == QUERY_REF
    units = [p["value"] for p in override["properties"] if p["id"] == "unit"]
    assert units == ["percentunit"]


def override_props(panel: dict, ref: str) -> dict:
    [override] = [
        o
        for o in panel["fieldConfig"]["overrides"]
        if o["matcher"] == {"id": "byFrameRefID", "options": ref}
    ]
    return {p["id"]: p["value"] for p in override["properties"]}


def test_error_share_has_its_own_left_axis_scaled_to_the_slo():
    panel = next(p for p in dashboard()["panels"] if p["id"] == ERROR_PANEL)
    assert panel["fieldConfig"]["defaults"]["custom"]["axisPlacement"] == RIGHT_AXIS
    share = override_props(panel, QUERY_REF)
    assert share["custom.axisPlacement"] == LEFT_AXIS
    assert share["min"] == 0
    assert share["custom.axisSoftMax"] == SLO_ERROR_RATE * SLO_HEADROOM


def test_lag_records_sit_on_the_right_axis_without_the_seconds_slo_line():
    panel = next(p for p in dashboard()["panels"] if p["id"] == LAG_PANEL)
    defaults = panel["fieldConfig"]["defaults"]
    assert defaults["unit"] == "s"
    assert defaults["custom"]["axisPlacement"] == LEFT_AXIS
    assert defaults["custom"]["axisSoftMax"] == SLO_LAG_S * SLO_HEADROOM
    records = override_props(panel, RECORDS_REF)
    assert records["custom.axisPlacement"] == RIGHT_AXIS
    assert records["unit"] == "none"
    assert records["custom.thresholdsStyle"] == {"mode": "off"}


def test_scaling_panel_overlays_shards_on_p99():
    panel = next(p for p in dashboard()["panels"] if p["id"] == SCALING_PANEL)
    exprs = {t["refId"]: t["expr"] for t in panel["targets"]}
    p99_rule = next(r for r in alert_rules() if r["title"] == P99_RULE)
    assert exprs[QUERY_REF] + P99_EXPR_SUFFIX == rule_query(p99_rule)["model"]["expr"]
    assert "kv_ring_shards" in exprs[SHARDS_REF]
    assert "kv_migration_active" in exprs[MIGRATION_REF]
    assert panel["fieldConfig"]["defaults"]["unit"] == "s"
    for ref in (SHARDS_REF, MIGRATION_REF):
        assert override_props(panel, ref)["custom.axisPlacement"] == RIGHT_AXIS
        assert override_props(panel, ref)["unit"] == "none"
        assert override_props(panel, ref)["custom.thresholdsStyle"] == {"mode": "off"}
    assert override_props(panel, MIGRATION_REF)["max"] == 1


def test_migration_panel_shows_a_rate_not_a_cumulative_counter():
    panel = next(p for p in dashboard()["panels"] if p["id"] == MIGRATION_PANEL)
    [target] = panel["targets"]
    assert "kv_migration_keys_total" in target["expr"]
    assert any(f in target["expr"] for f in MIGRATION_RATE_FUNCTIONS)
