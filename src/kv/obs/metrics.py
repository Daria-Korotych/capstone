from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from fastapi import Response
from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.exposition import CONTENT_TYPE_LATEST

from kv.coordinator.ringstate import RUNNING, RingState
from kv.storage import VersionedStore

if TYPE_CHECKING:
    from kv.coordinator.registry import ReplicaRegistry

# ADR-0014: 1 ms .. 2.5 s.
BUCKETS_S = (0.001, 0.002, 0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.15, 0.25, 0.5, 1.0, 2.5)
REPLICA_LABELS = ("shard", "replica", "role")


class CoordinatorMetrics:
    def __init__(self, registry: CollectorRegistry) -> None:
        self.requests = Counter(
            "kv_requests_total", "Item requests by operation and status class",
            ("op", "status"), registry=registry,
        )  # fmt: skip
        self.duration = Histogram(
            "kv_request_duration_seconds", "Item request latency",
            ("op",), buckets=BUCKETS_S, registry=registry,
        )  # fmt: skip
        self.upstream_errors = Counter(
            "kv_upstream_errors_total", "5xx answers by error code",
            ("reason",), registry=registry,
        )  # fmt: skip
        self.read_fallbacks = Counter(
            "kv_read_fallbacks_total", "Reads that fell back to another replica",
            ("shard",), registry=registry,
        )  # fmt: skip
        self.migration_keys = Counter(
            "kv_migration_keys_total", "Keys handled by ring migration: copied or skipped",
            ("result",), registry=registry,
        )  # fmt: skip


class RingCollector:
    """Ring size and migration activity, read from the ring state at scrape time."""

    def __init__(self, ring: RingState) -> None:
        self._ring = ring

    def collect(self) -> Iterable[GaugeMetricFamily]:
        ring = self._ring.to_json()  # one consistent snapshot
        running = ring["migration"]["state"] == RUNNING
        return [
            GaugeMetricFamily("kv_ring_shards", "Shards in the routing ring", len(ring["shards"])),
            GaugeMetricFamily("kv_migration_active", "1 while a migration runs", int(running)),
        ]


class RegistryCollector:
    """Liveness and lag per replica, read from the registry at scrape time."""

    def __init__(self, replicas: ReplicaRegistry) -> None:
        self._replicas = replicas

    def collect(self) -> Iterable[GaugeMetricFamily]:
        up = GaugeMetricFamily(
            "kv_replica_up", "1 if the replica heartbeats", labels=REPLICA_LABELS
        )
        lag_records = GaugeMetricFamily(
            "kv_replica_lag_records", "Records behind the leader", labels=REPLICA_LABELS
        )
        lag_seconds = GaugeMetricFamily(
            "kv_replica_lag_seconds", "Seconds behind the leader", labels=REPLICA_LABELS
        )
        for shard in self._replicas.views():
            for replica in shard.replicas:
                labels = [shard.shard_id, replica.replica_id, replica.role]
                up.add_metric(labels, int(replica.alive))
                lag_records.add_metric(labels, replica.lag_records)
                lag_seconds.add_metric(labels, replica.lag_seconds)
        return [up, lag_records, lag_seconds]


class ReplicaMetrics:
    def __init__(self, registry: CollectorRegistry, shard: str, replica: str) -> None:
        self._registry = registry
        self._labels = (shard, replica)
        self.reads = Counter(
            "kv_replica_reads_total", "Internal reads served",
            ("shard", "replica"), registry=registry,
        ).labels(shard, replica)  # fmt: skip
        self.replicate_duration = Histogram(
            "kv_replicate_duration_seconds", "Leader time to replicate one write",
            ("shard",), buckets=BUCKETS_S, registry=registry,
        ).labels(shard)  # fmt: skip

    def track_items(self, store: VersionedStore) -> None:
        shard, replica = self._labels

        class ItemsCollector:
            def collect(self) -> Iterable[GaugeMetricFamily]:
                items = GaugeMetricFamily(
                    "kv_replica_items", "Live items held", labels=("shard", "replica")
                )
                items.add_metric([shard, replica], store.live_count())
                return [items]

        self._registry.register(ItemsCollector())


def metrics_response(registry: CollectorRegistry) -> Response:
    return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)
