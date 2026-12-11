from urllib.parse import quote

import pytest
from cluster import asgi_router
from fastapi.testclient import TestClient

from kv.settings import Settings
from kv.shard.app import create_shard_app

SHARD_ID = "s1"
REPLICA_ID = "r1"
TABLE = "users"
SPECIAL_PK = "a/b?c#d %25 ключ"
ROUTER_HOST = "shard:8081"
NOT_FOUND = {"error": "not_found"}
TS = 1.0


def entry(offset, pk, sk=None):
    return {
        "offset": offset, "op": "put", "table": TABLE, "pk": pk, "sk": sk,
        "item": {"v": offset}, "ts": TS, "hlc": offset, "replica_id": "",
    }  # fmt: skip


@pytest.fixture
def client(tmp_path):
    settings = Settings(
        role="shard",
        shard_id=SHARD_ID,
        replica_id=REPLICA_ID,
        replica_role="follower",
        data_dir=tmp_path,
    )
    return TestClient(create_shard_app(settings))


def url(pk):
    return f"/internal/items/{TABLE}/{quote(pk, safe='')}"


def seed(client, *entries):
    assert client.post("/internal/replicate", json={"entries": list(entries)}).status_code == 200


def test_get_absent_is_404(client):
    response = client.get(url("u1"))
    assert response.status_code == 404
    assert response.json() == NOT_FOUND


def test_sk_is_part_of_the_key(client):
    seed(client, entry(1, "u1", sk="a"))
    assert client.get(url("u1")).status_code == 404
    assert client.get(url("u1"), params={"sk": "a"}).json()["item"] == {"v": 1}


def test_empty_sk_is_treated_as_absent(client):
    seed(client, entry(1, "u1"))
    assert client.get(url("u1"), params={"sk": ""}).json()["item"] == {"v": 1}


async def test_pk_with_slash_percent_and_unicode_roundtrip(tmp_path):
    # ASGITransport decodes the path once, like a real server; TestClient decodes twice.
    settings = Settings(role="shard", replica_role="follower", data_dir=tmp_path)
    async with asgi_router({ROUTER_HOST: create_shard_app(settings)}) as http:
        base = f"http://{ROUTER_HOST}"
        await http.post(f"{base}/internal/replicate", json={"entries": [entry(1, SPECIAL_PK)]})
        response = await http.get(base + url(SPECIAL_PK))
    assert response.json()["pk"] == SPECIAL_PK


def test_health_reports_replica_state(client):
    seed(client, entry(1, "u1"))
    assert client.get("/health").json() == {
        "status": "ok",
        "role": "shard",
        "replica_role": "follower",
        "shard_id": SHARD_ID,
        "replica_id": REPLICA_ID,
        "items": 1,
        "last_offset": 1,
        "reads": 0,
        "ready": True,
    }
