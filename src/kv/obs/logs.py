import hashlib
import json
import logging
import re
import sys
import time
import uuid
from contextvars import ContextVar
from datetime import UTC, datetime

from fastapi import FastAPI, Request

# Log full request URLs at INFO, and a URL carries the key.
QUIET_LOGGERS = ("httpx", "httpcore")
TRACE_HEADER = "X-Trace-Id"
# A client-supplied id is copied into every log line and forwarded to every replica.
MAX_TRACE_ID_LENGTH = 64
TRACE_ID_RE = re.compile(rf"[A-Za-z0-9._-]{{1,{MAX_TRACE_ID_LENGTH}}}")
# uvicorn sets these up before the app loads; their records must reach the JSON handler too.
UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")
PK_HASH_LENGTH = 12
MS_PER_S = 1000
SERVER_ERROR = 500
# Only these `extra` fields reach the output: nothing else (values, tokens) can leak by accident.
EXTRA_FIELDS = (
    "method",
    "route",
    "status",
    "duration_ms",
    "shard",
    "replica",
    "pk_hash",
    "batch",
)

trace_id: ContextVar[str] = ContextVar("trace_id")


def pk_hash(pk: str) -> str:
    """Stable correlation id for a key; the key itself never goes into a log."""
    return hashlib.sha256(pk.encode()).hexdigest()[:PK_HASH_LENGTH]


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "trace_id": trace_id.get(None),
            "msg": record.getMessage(),
        }
        line.update({f: getattr(record, f) for f in EXTRA_FIELDS if hasattr(record, f)})
        return json.dumps(line, ensure_ascii=False)


class JsonHandler(logging.StreamHandler):
    """Marks the handler configure_logging installed, so a repeat call replaces only it."""


def configure_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    root.handlers = [h for h in root.handlers if not isinstance(h, JsonHandler)]
    handler = JsonHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)
    root.setLevel(level)
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    for name in UVICORN_LOGGERS:
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers = []
        uvicorn_logger.propagate = True


def install_trace_middleware(
    app: FastAPI, logger_name: str, fields: dict[str, str] | None = None
) -> None:
    """Adopts or mints the trace id, logs one access line per request, echoes the id back.

    The line carries the route template, never the raw path, which contains the key.
    """
    access_log = logging.getLogger(logger_name)

    @app.middleware("http")
    async def trace(request: Request, call_next):
        supplied = request.headers.get(TRACE_HEADER, "")
        token = trace_id.set(supplied if TRACE_ID_RE.fullmatch(supplied) else uuid.uuid4().hex)
        started = time.perf_counter()
        status = SERVER_ERROR
        try:
            response = await call_next(request)
            status = response.status_code
            response.headers[TRACE_HEADER] = trace_id.get()
            return response
        finally:
            extra = {
                "method": request.method,
                "route": getattr(request.scope.get("route"), "path", "-"),
                "status": status,
                "duration_ms": round((time.perf_counter() - started) * MS_PER_S, 2),
                **(fields or {}),
            }
            if "pk" in request.path_params:
                extra["pk_hash"] = pk_hash(request.path_params["pk"])
            access_log.info("request", extra=extra)
            trace_id.reset(token)
