from urllib.parse import quote

import pytest
from cluster import asgi_router
from fastapi.testclient import TestClient

from kv.settings import Settings
from kv.shard.app import create_shard_app

TABLE = "users"
PK = "u1"
LOG_FILE = "log.jsonl"
TS = 1.0
GAP_BODY = {"error": "gap", "last_offset": 0}
PAGE_LIMIT = 2
BAD_REQUEST = 400
UNPROCESSABLE = 422
BOGUS_OP = "bogus"


def entry(offset, op="put", pk=PK, item=None):
    if item is None and op == "put":
        item = {"id": pk, "n": offset}
    return {
        "offset": offset,
        "op": op,
        "table": TABLE,
        "pk": pk,
        "sk": None,
        "item": item,
        "ts": TS,
        "hlc": offset,
        "replica_id": "",
    }


def item_url(pk=PK):
    return f"/internal/items/{TABLE}/{quote(pk, safe='')}"


def make_client(data_dir):
    settings = Settings(
        role="shard", shard_id="s1", replica_id="r2", replica_role="follower", data_dir=data_dir
    )
    return TestClient(create_shard_app(settings))


@pytest.fixture
def client(tmp_path):
    return make_client(tmp_path)


def replicate(client, *offsets):
    return client.post("/internal/replicate", json={"entries": [entry(o) for o in offsets]})


def test_replicate_applies_in_order(client):
    response = replicate(client, 1, 2, 3)
    assert response.status_code == 200
    assert response.json() == {"last_offset": 3}
    got = client.get(item_url()).json()
    assert got["item"] == {"id": PK, "n": 3}
    assert got["version"] == 3


def test_replicate_gap_returns_409(client):
    response = replicate(client, 5)
    assert response.status_code == 409
    assert response.json() == GAP_BODY


def test_replicate_duplicate_is_200_noop(client, tmp_path):
    assert replicate(client, 1, 2).status_code == 200
    assert replicate(client, 1, 2).status_code == 200
    assert len((tmp_path / LOG_FILE).read_text().splitlines()) == 2


def test_restart_replays_log(client, tmp_path):
    replicate(client, 1, 2, 3)
    reborn = make_client(tmp_path)
    health = reborn.get("/health").json()
    assert health["last_offset"] == 3
    assert health["items"] == 1
    assert reborn.get(item_url()).json()["version"] == 3


def test_repair_applies_only_newer(client):
    assert client.post("/internal/repair", json=entry(4)).json() == {"applied": True}
    assert client.post("/internal/repair", json=entry(2)).json() == {"applied": False}
    assert client.get("/health").json()["last_offset"] == 0


def test_log_endpoint_pages(client):
    replicate(client, 1, 2, 3, 4, 5)
    response = client.get("/internal/log", params={"after": 1, "limit": PAGE_LIMIT})
    assert [e["offset"] for e in response.json()["entries"]] == [2, 3]


def test_log_limit_below_one_rejected(client):
    assert client.get("/internal/log", params={"limit": 0}).status_code == BAD_REQUEST


def test_tombstone_visible_internally(client):
    client.post("/internal/replicate", json={"entries": [entry(1), entry(2, op="delete")]})
    response = client.get(item_url())
    assert response.status_code == 200
    assert response.json()["op"] == "delete"


def test_get_never_seen_is_404_and_counts_reads(client):
    assert client.get(item_url()).status_code == 404
    assert client.get("/health").json()["reads"] == 1


async def test_asgi_router_dispatches_by_host(tmp_path):
    hosts = {"a:8081": tmp_path / "a", "b:8081": tmp_path / "b"}
    apps = {
        host: create_shard_app(Settings(role="shard", replica_id=host, data_dir=path))
        for host, path in hosts.items()
    }
    async with asgi_router(apps) as http:
        health = [(await http.get(f"http://{host}/health")).json() for host in hosts]
    assert [h["replica_id"] for h in health] == list(hosts)


def test_invalid_op_rejected_and_log_unchanged(client, tmp_path):
    bad = entry(1) | {"op": BOGUS_OP}
    response = client.post("/internal/replicate", json={"entries": [bad]})
    assert response.status_code == UNPROCESSABLE
    assert not (tmp_path / LOG_FILE).exists()


FAR_FUTURE_HLC = 1 << 60
HTTP_OK = 200


def test_follower_observes_hlc(client):
    far = {**entry(1), "hlc": FAR_FUTURE_HLC}
    assert client.post("/internal/replicate", json={"entries": [far]}).status_code == HTTP_OK
    assert client.app.state.replica.clock.last >= FAR_FUTURE_HLC


def test_repair_observes_hlc(client):
    clock = client.app.state.replica.clock
    assert clock.last < FAR_FUTURE_HLC
    repair = {**entry(1), "hlc": FAR_FUTURE_HLC}
    assert client.post("/internal/repair", json=repair).status_code == HTTP_OK
    assert clock.last >= FAR_FUTURE_HLC
