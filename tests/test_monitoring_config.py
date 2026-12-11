import json
from pathlib import Path

import yaml
from prometheus_client import CollectorRegistry

from kv.obs.metrics import CoordinatorMetrics, RegistryCollector, ReplicaMetrics
from kv.storage import VersionedStore

MONITORING = Path(__file__).resolve().parent.parent / "monitoring"
RULES_FILE = MONITORING / "grafana/provisioning/alerting/rules.yml"
DASHBOARD_FILE = MONITORING / "grafana/dashboards/kv-cluster.json"
EXPECTED_FOR = {"ReplicaDown": "15s", "HighP99": "2m", "ReplicationLagHigh": "1m"}
PANEL_COUNT = 6
SLO_LATENCY_S = 0.15
SLO_ERROR_RATE = 0.005
SLO_LAG_S = 5
COUNTER_SUFFIX = "_total"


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


def dashboard() -> dict:
    return json.loads(DASHBOARD_FILE.read_text())


def threshold_values(panel: dict) -> set[float]:
    steps = panel["fieldConfig"]["defaults"].get("thresholds", {}).get("steps", [])
    return {step["value"] for step in steps if step["value"] is not None}


def test_three_alert_rules():
    assert {rule["title"]: rule["for"] for rule in alert_rules()} == EXPECTED_FOR


def test_every_metric_is_used():
    used_in = RULES_FILE.read_text() + DASHBOARD_FILE.read_text()
    unused = {name for name in registered_metric_names() if name not in used_in}
    assert not unused


def test_dashboard_has_six_panels_and_slo_lines():
    panels = dashboard()["panels"]
    assert len(panels) == PANEL_COUNT
    thresholds = set().union(*(threshold_values(panel) for panel in panels))
    assert {SLO_LATENCY_S, SLO_ERROR_RATE, SLO_LAG_S} <= thresholds
