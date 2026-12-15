import json
import logging
import re
from urllib.parse import quote

import pytest
from cluster import (
    CREATED,
    REPLICA_SUFFIXES,
    Cluster,
    replica_id,
    started,
)
from test_coordinator_replicated import (
    ITEM_V1,
    PK,
    item_url,
)

from kv.obs.logs import (
    MAX_TRACE_ID_LENGTH,
    QUIET_LOGGERS,
    TRACE_HEADER,
    JsonFormatter,
    JsonHandler,
    configure_logging,
    pk_hash,
)

TRACE = "t1"
ECHOED_TRACE = "abc"
GENERATED_TRACE_RE = re.compile(r"^[0-9a-f]{32}$")
ITEM_ROUTE = "/tables/{table}/items/{pk:path}"
SPECIAL_PK = "a/b?c#d ключ"
SECRET_VALUE = "s3cr3t-value"
SECRET_TOKEN = "tok.en.x"
SERVER_ERROR = 500
REQUIRED_FIELDS = {"ts", "level", "logger", "trace_id", "msg"}


class JsonCapture(logging.Handler):
    """Formats each record at emit time, in the context that logged it."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.setFormatter(JsonFormatter())
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))

    def parsed(self) -> list[dict]:
        return [json.loads(line) for line in self.lines]


@pytest.fixture
def capture():
    """Production logging setup plus a handler that keeps the formatted lines."""
    root = logging.getLogger()
    saved = (
        list(root.handlers),
        root.level,
        {n: logging.getLogger(n).level for n in QUIET_LOGGERS},
    )
    configure_logging()
    handler = JsonCapture()
    root.addHandler(handler)
    yield handler
    root.handlers, level, quiet = saved
    root.setLevel(level)
    for name, quiet_level in quiet.items():
        logging.getLogger(name).setLevel(quiet_level)


@pytest.fixture
async def cluster(tmp_path):
    c = Cluster(tmp_path)
    await started(c)
    yield c
    await c.close()


def test_log_line_is_json(capture):
    logging.getLogger("kv.test").info("hello %s", "world")
    (line,) = capture.parsed()
    assert REQUIRED_FIELDS <= line.keys()
    assert line["msg"] == "hello world"
    assert line["logger"] == "kv.test"


def test_configure_logging_is_idempotent(capture):
    configure_logging()
    configure_logging()
    installed = [h for h in logging.getLogger().handlers if isinstance(h, JsonHandler)]
    assert len(installed) == 1


def test_pk_hash_hides_pk():
    assert pk_hash(PK) == pk_hash(PK) != pk_hash("u2")
    assert PK not in pk_hash(PK)


async def test_trace_id_echoed_or_generated(cluster):
    echoed = await cluster.get("/health", headers={TRACE_HEADER: ECHOED_TRACE})
    assert echoed.headers[TRACE_HEADER] == ECHOED_TRACE
    generated = await cluster.get("/health")
    assert GENERATED_TRACE_RE.match(generated.headers[TRACE_HEADER])


async def test_trace_id_reaches_leader_and_followers(cluster, capture):
    owner = cluster.owner(PK)
    response = await cluster.put(item_url(), json=ITEM_V1, headers={TRACE_HEADER: TRACE})
    assert response.status_code == CREATED
    await cluster.drain()
    traced = [line for line in capture.parsed() if line["trace_id"] == TRACE]
    assert any(line["logger"] == "kv.coordinator" for line in traced)
    for suffix in REPLICA_SUFFIXES:
        rid = replica_id(owner, suffix)
        assert any(line.get("replica") == rid for line in traced), rid
    replicated = [line for line in traced if line["msg"] == "replicate"]
    assert {line["replica"] for line in replicated} == {
        replica_id(owner, suffix) for suffix in REPLICA_SUFFIXES[1:]
    }
    assert all(line["batch"] == 1 for line in replicated)


async def test_logs_have_no_values_pk_or_token(cluster, capture):
    url = f"/tables/users/items/{quote(SPECIAL_PK, safe='')}"
    response = await cluster.put(
        url,
        json={"secret": SECRET_VALUE},
        headers={"Authorization": f"Bearer {SECRET_TOKEN}"},
    )
    assert response.status_code == CREATED
    await cluster.drain()
    text = "\n".join(capture.lines)
    for forbidden in (SPECIAL_PK, quote(SPECIAL_PK, safe=""), SECRET_VALUE, SECRET_TOKEN):
        assert forbidden not in text
    access = [line for line in capture.parsed() if line.get("route") == ITEM_ROUTE]
    assert access


@pytest.mark.parametrize("supplied", ["x" * (MAX_TRACE_ID_LENGTH + 1), "a;b<script>", "a b", ""])
async def test_invalid_trace_id_is_replaced(cluster, supplied):
    response = await cluster.get("/health", headers={TRACE_HEADER: supplied})
    assert GENERATED_TRACE_RE.match(response.headers[TRACE_HEADER])


async def test_max_length_trace_id_is_kept(cluster):
    trace = "a" * MAX_TRACE_ID_LENGTH
    response = await cluster.get("/health", headers={TRACE_HEADER: trace})
    assert response.headers[TRACE_HEADER] == trace


def test_uvicorn_records_go_through_json_formatter(capture):
    uvicorn_logger = logging.getLogger("uvicorn.error")
    uvicorn_logger.addHandler(logging.NullHandler())  # what uvicorn's own dictConfig leaves
    uvicorn_logger.propagate = False
    configure_logging()
    uvicorn_logger.error("boom")
    assert any(line["logger"] == "uvicorn.error" for line in capture.parsed())


async def test_unhandled_exception_does_not_leak_pk(cluster, capture):
    async def explode(*_args):
        raise KeyError(SPECIAL_PK)

    cluster.coordinator.state.backend.get = explode
    url = f"/tables/users/items/{quote(SPECIAL_PK, safe='')}"
    with pytest.raises(KeyError):
        await cluster.get(url)
    assert any(line.get("status") == SERVER_ERROR for line in capture.parsed())
    assert SPECIAL_PK not in "\n".join(capture.lines)
