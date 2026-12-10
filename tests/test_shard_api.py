from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from kv.settings import Settings
from kv.shard.app import create_shard_app

SHARD_ID = "s1"
REPLICA_ID = "r1"
TABLE = "users"
# No literal "%25": TestClient decodes the path twice, so it would not round-trip here.
SPECIAL_PK = "a/b?c#d ключ"
NOT_FOUND = {"error": "not_found"}
TS = 1.0


def entry(offset, pk, sk=None):
    return {
        "offset": offset, "op": "put", "table": TABLE, "pk": pk, "sk": sk,
        "item": {"v": offset}, "ts": TS,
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


def test_pk_with_slash_and_unicode_roundtrip(client):
    seed(client, entry(1, SPECIAL_PK))
    assert client.get(url(SPECIAL_PK)).json()["pk"] == SPECIAL_PK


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
