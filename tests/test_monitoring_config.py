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
LATENCY_PANEL, ERROR_PANEL, LAG_PANEL = 2, 4, 5
SLO_BY_PANEL = {LATENCY_PANEL: 0.15, ERROR_PANEL: 0.005, LAG_PANEL: 5}
QUERY_REF = "A"
EXPR_DATASOURCE = "__expr__"
PANEL_COUNT = 6
SLO_LATENCY_S = 0.15
SLO_ERROR_RATE = 0.005
SLO_LAG_S = 5
COUNTER_SUFFIX = "_total"
HISTOGRAM_SERIES = "(_bucket|_sum|_count)?"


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


def test_dashboard_has_six_panels_and_slo_lines():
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
