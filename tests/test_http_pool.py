import pytest
from fastapi.testclient import TestClient

from kv.coordinator.app import create_coordinator_app
from kv.settings import DEFAULT_HTTP_POOL_SIZE, load_settings
from kv.shard.app import create_shard_app

EXPECTED_POOL_SIZE = 128
EXPECTED_KEEPALIVE_EXPIRY_S = 60.0
CUSTOM_POOL_SIZE = 7


def test_http_pool_size_setting():
    assert load_settings({"KV_ROLE": "shard"}).http_pool_size == EXPECTED_POOL_SIZE
    assert DEFAULT_HTTP_POOL_SIZE == EXPECTED_POOL_SIZE
    assert (
        load_settings(
            {"KV_ROLE": "shard", "KV_HTTP_POOL_SIZE": str(CUSTOM_POOL_SIZE)}
        ).http_pool_size
        == CUSTOM_POOL_SIZE
    )
    with pytest.raises(ValueError, match="KV_HTTP_POOL_SIZE"):
        load_settings({"KV_ROLE": "shard", "KV_HTTP_POOL_SIZE": "0"})


def _pool(client):
    # httpx exposes the limits only through its transport's connection pool.
    return client._transport._pool


def _assert_reuses_connections(client, size):
    pool = _pool(client)
    assert pool._max_connections == size
    assert pool._max_keepalive_connections == size
    assert pool._keepalive_expiry == EXPECTED_KEEPALIVE_EXPIRY_S


def test_internal_client_reuses_connections(tmp_path):
    coordinator = load_settings(
        {"KV_ROLE": "coordinator", "KV_CATALOG_PATH": str(tmp_path / "catalog.json")}
    )
    with TestClient(create_coordinator_app(coordinator)) as c:
        _assert_reuses_connections(c.app.state.http_client, coordinator.http_pool_size)

    shard = load_settings(
        {
            "KV_ROLE": "shard",
            "KV_DATA_DIR": str(tmp_path / "data"),
            "KV_HTTP_POOL_SIZE": str(CUSTOM_POOL_SIZE),
        }
    )
    with TestClient(create_shard_app(shard)) as c:
        _assert_reuses_connections(c.app.state.http_client, CUSTOM_POOL_SIZE)
    assert coordinator.http_pool_size == EXPECTED_POOL_SIZE
