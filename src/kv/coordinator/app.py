import logging
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from prometheus_client import CollectorRegistry

from kv.auth import ITEM_PATH_RE, install_auth_middleware, load_public_key
from kv.coordinator.backends import Backend, LocalBackend
from kv.coordinator.catalog import Catalog, TableConflict
from kv.coordinator.errors import ApiError
from kv.coordinator.migration import Migrator, settle_seconds
from kv.coordinator.models import ReplicaHeartbeat, RingUpdate, ShardView, TableDef
from kv.coordinator.registry import ReplicaRegistry
from kv.coordinator.replicated import ReplicatedBackend
from kv.coordinator.ringstate import RUNNING, MigrationRunning, RingState
from kv.hlc import physical_ms
from kv.http import internal_client
from kv.obs.logs import install_trace_middleware
from kv.obs.metrics import (
    CoordinatorMetrics,
    RegistryCollector,
    RingCollector,
    metrics_response,
)
from kv.settings import ROLE_COORDINATOR, Settings

log = logging.getLogger(__name__)

ITEM_PATH = "/tables/{table}/items/{pk:path}"
QUORUM_HEADER = "X-Kv-Quorum"
WEAK_QUORUM = "weak"
STATUS_CREATED = 201
ETAG_HEADER = "ETag"
WRITTEN_AT_HEADER = "X-Kv-Written-At"
MS_PER_S = 1000
# Bounded label values: any other method (even one rejected before auth) is "other".
COUNTED_OPS = {"GET": "get", "HEAD": "head", "PUT": "put", "DELETE": "delete"}
OTHER_OP = "other"
STATUS_OK = 200
STATUS_ACCEPTED = 202
STATUS_SERVER_ERROR_FLOOR = 500
STATUS_CLASS_DIVISOR = 100


def host_port(url: str) -> str:
    """Prometheus targets are host:port; an advertised URL may carry a scheme."""
    return urlsplit(url).netloc if "://" in url else url


def create_coordinator_app(
    settings: Settings,
    registry: ReplicaRegistry | None = None,
    client: httpx.AsyncClient | None = None,
    ring: RingState | None = None,
) -> FastAPI:
    """`client` reaches the replicas; when omitted, sharded mode opens and closes its own."""
    catalog = Catalog(settings.catalog_path)
    if registry is None:
        registry = ReplicaRegistry(settings.dead_after_s, settings.max_lag)
    if ring is None:
        ring = RingState(settings.ring_state_path, settings.ring_shards, settings.vnodes)
    metrics_registry = CollectorRegistry()
    metrics = CoordinatorMetrics(metrics_registry)
    own_client = None
    migrator = None
    backend: Backend = LocalBackend()
    weak = False
    if settings.mode == "sharded":
        if client is None:
            client = own_client = internal_client(settings)
        backend = ReplicatedBackend(
            ring, registry, client, settings.w, settings.r, metrics.read_fallbacks
        )
        migrator = Migrator(
            ring,
            registry,
            client,
            settings.w,
            settings.vnodes,
            settle_s=settle_seconds(settings),
            metrics=metrics,
        )
        weak = settings.r + settings.w <= settings.n
        if weak:
            log.warning(
                "R + W <= N (%d + %d <= %d): reads may be stale",
                settings.r,
                settings.w,
                settings.n,
            )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        # A migration that was running when the coordinator stopped starts over; a failed one
        # waits for an explicit PUT /ring.
        if migrator is not None and ring.status.state == RUNNING:
            migrator.start(resume=True)
        yield
        if migrator is not None and migrator.task is not None:
            migrator.task.cancel()
        if own_client is not None:
            await own_client.aclose()

    app = FastAPI(lifespan=lifespan)
    if settings.jwt_public_key:
        # Added first, so trace and metrics wrap it: a 401/403 still gets a trace id and a count.
        install_auth_middleware(app, load_public_key(settings.jwt_public_key))
    install_trace_middleware(app, "kv.coordinator")
    app.state.registry = registry
    app.state.ring = ring
    app.state.metrics = metrics
    app.state.migrator = migrator
    # Moves keys after PUT /ring has switched the ring; nothing to move in local mode.
    app.state.start_migration = migrator.start if migrator is not None else lambda: None
    app.state.backend = backend
    app.state.metrics_registry = metrics_registry
    metrics_registry.register(RegistryCollector(registry))
    metrics_registry.register(RingCollector(ring))

    @app.middleware("http")
    async def count_requests(request: Request, call_next):
        started = time.perf_counter()
        status = STATUS_SERVER_ERROR_FLOOR
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            # By path, not route: a request rejected before routing (401/403) still counts.
            if ITEM_PATH_RE.match(request.url.path):
                op = COUNTED_OPS.get(request.method, OTHER_OP)
                metrics.requests.labels(op, f"{status // STATUS_CLASS_DIVISOR}xx").inc()
                metrics.duration.labels(op).observe(time.perf_counter() - started)

    if weak:

        @app.middleware("http")
        async def mark_weak_quorum(request: Request, call_next):
            response = await call_next(request)
            if ITEM_PATH_RE.match(request.url.path):
                response.headers[QUORUM_HEADER] = WEAK_QUORUM
            return response

    @app.exception_handler(ApiError)
    async def api_error(request: Request, exc: ApiError):
        if exc.status >= STATUS_SERVER_ERROR_FLOOR:
            metrics.upstream_errors.labels(exc.body["error"]).inc()
            log.warning(
                "%s %s -> %d %s cause=%s",
                request.method,
                getattr(request.scope.get("route"), "path", "-"),  # template: no keys in logs
                exc.status,
                exc.body,
                exc.cause or "-",
            )
        return JSONResponse(exc.body, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_: Request, exc: RequestValidationError):
        return JSONResponse({"error": "bad_request", "detail": str(exc.errors())}, status_code=400)

    def bad_request(detail: str) -> ApiError:
        return ApiError(400, "bad_request", detail)

    def table_of(name: str) -> TableDef:
        table = catalog.get(name)
        if table is None:
            raise ApiError(404, "not_found", f"unknown table {name!r}")
        return table

    def sort_key_of(table: TableDef, pk: str, sk: str | None) -> str | None:
        if not pk:
            raise bad_request("pk must not be empty")
        sk = sk or None  # an empty ?sk= is the same as no sk
        if (sk is None) != (table.sort_key is None):
            raise bad_request("sk is required if and only if the table has a sort_key")
        return sk

    def set_etag(response: Response, hlc: int | None) -> None:
        if hlc is not None:
            response.headers[ETAG_HEADER] = f'"{hlc}"'

    @app.post("/tables", response_model=TableDef, response_model_exclude_none=True)
    def create_table(table: TableDef, response: Response):
        try:
            outcome = catalog.create(table)
        except TableConflict:
            raise ApiError(409, "conflict", "table exists with different keys") from None
        response.status_code = 201 if outcome == "created" else 200
        return table

    @app.get("/tables", response_model_exclude_none=True)
    def list_tables() -> list[TableDef]:
        return catalog.list()

    @app.get("/tables/{table}", response_model_exclude_none=True)
    def get_table(table: str) -> TableDef:
        return table_of(table)

    # The body is parsed by hand: the table lookup (404) must come before body validation (400).
    @app.put(ITEM_PATH)
    async def put_item(
        table: str, pk: str, request: Request, response: Response, sk: str | None = None
    ):
        t = table_of(table)
        sk = sort_key_of(t, pk, sk)
        try:
            body = await request.json()
        except ValueError:
            raise bad_request("body must be JSON") from None
        if not isinstance(body, dict):
            raise bad_request("body must be a JSON object")
        keys = {t.partition_key: pk, **({t.sort_key: sk} if t.sort_key else {})}
        for attr, value in keys.items():
            if attr in body and body[attr] != value:
                raise bad_request(f"{attr} in body must be the string {value!r} from the path")
        item = {**body, **keys}
        created, hlc = await backend.put(table, pk, sk, item)
        response.status_code = 201 if created else 200
        set_etag(response, hlc)
        return item

    @app.get(ITEM_PATH)
    async def get_item(table: str, pk: str, response: Response, sk: str | None = None):
        found = await backend.get(table, pk, sort_key_of(table_of(table), pk, sk))
        if found is None:
            raise ApiError(404, "not_found")
        item, hlc = found
        set_etag(response, hlc)
        if hlc is not None:
            written_at = datetime.fromtimestamp(physical_ms(hlc) / MS_PER_S, UTC)
            response.headers[WRITTEN_AT_HEADER] = written_at.isoformat(timespec="milliseconds")
        return item

    @app.head(ITEM_PATH)
    async def head_item(table: str, pk: str, sk: str | None = None):
        found = await backend.exists(table, pk, sort_key_of(table_of(table), pk, sk))
        return Response(status_code=200 if found else 404)

    @app.delete(ITEM_PATH, status_code=204)
    async def delete_item(table: str, pk: str, response: Response, sk: str | None = None):
        set_etag(response, await backend.delete(table, pk, sort_key_of(table_of(table), pk, sk)))

    @app.post("/shards")
    def heartbeat(hb: ReplicaHeartbeat, response: Response) -> ShardView:
        is_new, view = registry.heartbeat(hb)
        response.status_code = STATUS_CREATED if is_new else STATUS_OK
        return view

    @app.get("/shards")
    def list_shards() -> list[ShardView]:
        return registry.views()

    @app.delete("/shards/{id}", status_code=204)
    def delete_shard(id: str):  # noqa: A002 - name fixed by the contract path
        registry.remove(id)

    @app.get("/ring")
    def get_ring():
        return ring.to_json()

    @app.put("/ring", status_code=STATUS_ACCEPTED)
    async def put_ring(update: RingUpdate):
        shards = tuple(dict.fromkeys(update.shards))  # a repeated id is one ring member
        if not shards:
            raise ApiError(400, "empty_ring")
        if ring.status.state == RUNNING or (migrator is not None and migrator.busy):
            raise ApiError(409, "migration_running")
        for shard_id in shards:
            if not registry.ready(shard_id, settings.n):
                raise ApiError(400, "shard_not_ready", shard=shard_id)
        try:
            ring.begin(shards)
        except MigrationRunning:  # another PUT won the race since the check above
            raise ApiError(409, "migration_running") from None
        app.state.start_migration()
        return ring.to_json()

    @app.get("/version")
    def version():
        return {"version": settings.version, "built_at": settings.built_at}

    @app.get("/health")
    def health():
        return {
            "status": "ok",
            "mode": settings.mode,
            "shards": len(registry.views()),
            "n": settings.n,
            "w": settings.w,
            "r": settings.r,
            "version": settings.version,
            "ring": list(ring.shards),
            "migration": ring.status.state,
        }

    @app.get("/metrics")
    def prometheus_metrics():
        return metrics_response(metrics_registry)

    @app.get("/sd/targets")
    def sd_targets():
        groups = []
        if settings.advertise_url:
            groups.append(
                {
                    "targets": [host_port(settings.advertise_url)],
                    "labels": {"role": ROLE_COORDINATOR},
                }
            )
        for shard in registry.views():
            groups.extend(
                {
                    "targets": [host_port(replica.url)],
                    "labels": {
                        "role": replica.role,
                        "shard": shard.shard_id,
                        "replica": replica.replica_id,
                    },
                }
                for replica in shard.replicas
                if replica.alive
            )
        return groups

    return app
