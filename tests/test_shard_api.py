import base64
from urllib.parse import quote

import pytest
from cluster import asgi_router
from fastapi.testclient import TestClient

from kv.ring import RING_KEY_SEPARATOR, HashRing
from kv.settings import DEFAULT_VERSION, Settings
from kv.shard.app import create_shard_app

SHARD_ID = "s1"
REPLICA_ID = "r1"
TABLE = "users"
SPECIAL_PK = "a/b?c#d %25 ключ"
ROUTER_HOST = "shard:8081"
NOT_FOUND = {"error": "not_found"}
TS = 1.0


def entry(offset, pk, sk=None, op="put"):
    return {
        "offset": offset, "op": op, "table": TABLE, "pk": pk, "sk": sk,
        "item": {"v": offset} if op == "put" else None, "ts": TS, "hlc": offset, "replica_id": "",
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
        "version": DEFAULT_VERSION,
    }


SCAN_KEYS = 5
SCAN_PAGE = 2
SCAN_PAGES = 3
DELETED_PK = "k2"
OWN_SHARD = "shard-1"
OTHER_SHARD = "shard-2"
PURGE_VNODES = 16
PURGE_KEYS = 40
W = 2
BAD_REQUEST = 400
CONFLICT = 409


@pytest.fixture
def shard_app(tmp_path):
    settings = Settings(
        role="shard",
        shard_id=OWN_SHARD,
        replica_id=REPLICA_ID,
        replica_role="follower",
        data_dir=tmp_path,
    )
    return TestClient(create_shard_app(settings))


def test_scan_pages_in_key_order_with_tombstones(client):
    seed(client, *(entry(i, f"k{i}") for i in range(1, SCAN_KEYS + 1)))
    seed(client, entry(SCAN_KEYS + 1, DELETED_PK, op="delete"))
    pages, cursor = [], None
    while True:
        params = {"limit": SCAN_PAGE} | ({"after": cursor} if cursor else {})
        body = client.get("/internal/scan", params=params).json()
        pages.append(body["entries"])
        cursor = body["next"]
        if cursor is None:
            break
    scanned = [e for page in pages for e in page]
    assert len(pages) == SCAN_PAGES
    assert [e["pk"] for e in scanned] == [f"k{i}" for i in range(1, SCAN_KEYS + 1)]
    assert {e["pk"]: e["op"] for e in scanned}[DELETED_PK] == "delete"


def test_scan_rejects_bad_cursor(client):
    response = client.get("/internal/scan", params={"after": "not-a-cursor"})
    assert response.status_code == BAD_REQUEST


def test_purge_drops_keys_owned_elsewhere(shard_app):
    seed(shard_app, *(entry(i, f"k{i}") for i in range(1, PURGE_KEYS + 1)))
    ring = HashRing(PURGE_VNODES)
    ring.add(OWN_SHARD)
    ring.add(OTHER_SHARD)
    owner = {
        f"k{i}": ring.node_for(f"{TABLE}{RING_KEY_SEPARATOR}k{i}") for i in range(1, PURGE_KEYS + 1)
    }
    elsewhere = [pk for pk, shard in owner.items() if shard == OTHER_SHARD]
    assert 0 < len(elsewhere) < PURGE_KEYS
    response = shard_app.post(
        "/internal/purge", json={"shards": [OWN_SHARD, OTHER_SHARD], "vnodes": PURGE_VNODES}
    )
    assert response.json() == {"dropped": len(elsewhere)}
    for pk, shard in owner.items():
        assert shard_app.get(url(pk)).status_code == (404 if shard == OTHER_SHARD else 200)


def test_import_on_follower_is_409(shard_app):
    response = shard_app.post(
        "/internal/import", params={"w": W}, json={"entries": [entry(1, "k1")]}
    )
    assert response.status_code == CONFLICT
    assert response.json() == {"error": "not_leader"}


def test_version_endpoint(client):
    assert client.get("/version").json() == {
        "version": DEFAULT_VERSION,
        "built_at": DEFAULT_VERSION,
    }


UNPROCESSABLE = 422
UNAVAILABLE = 503
EMPTY_SK = ""


class AlwaysAcked:
    async def replicate(self, entry, needed, timeout):
        return True


@pytest.fixture
def leader_app(tmp_path):
    settings = Settings(
        role="shard",
        shard_id=OWN_SHARD,
        replica_id=REPLICA_ID,
        replica_role="leader",
        data_dir=tmp_path,
    )
    app = create_shard_app(settings)
    app.state.replica.ready = True
    app.state.replica.replicator = AlwaysAcked()
    return TestClient(app)


@pytest.mark.parametrize("shards", [[], [OTHER_SHARD]], ids=["empty", "without-own-shard"])
def test_purge_rejects_ring_without_own_shard(shard_app, shards):
    seed(shard_app, entry(1, "k1"))
    response = shard_app.post("/internal/purge", json={"shards": shards, "vnodes": PURGE_VNODES})
    assert response.status_code == BAD_REQUEST
    assert shard_app.get(url("k1")).status_code == 200


def test_purge_rejects_non_positive_vnodes(shard_app):
    response = shard_app.post("/internal/purge", json={"shards": [OWN_SHARD], "vnodes": 0})
    assert response.status_code == UNPROCESSABLE


@pytest.mark.parametrize(
    "decoded", [b"[1, 2, 3]", b'{"a": 1, "b": 2, "c": 3}', b'["t", "p"]', b"not json"]
)
def test_scan_rejects_malformed_cursor(client, decoded):
    cursor = base64.urlsafe_b64encode(decoded).decode()
    response = client.get("/internal/scan", params={"after": cursor})
    assert response.status_code == BAD_REQUEST
    assert response.json() == {"error": "bad_cursor"}


def test_import_treats_empty_sk_as_absent(leader_app):
    seed(leader_app, entry(1, "k1"))
    imported = entry(2, "k1", sk=EMPTY_SK)
    response = leader_app.post("/internal/import", params={"w": 1}, json={"entries": [imported]})
    assert response.json() == {"copied": 1, "skipped": 0}
    body = leader_app.get("/internal/scan").json()
    assert [(e["pk"], e["sk"], e["hlc"]) for e in body["entries"]] == [("k1", None, 2)]


def test_scan_on_a_recovering_leader_is_503(leader_app):
    leader_app.app.state.replica.ready = False
    response = leader_app.get("/internal/scan")
    assert response.status_code == UNAVAILABLE
    assert response.json() == {"error": "leader_recovering"}
