import pytest

from kv.settings import (
    DEFAULT_CATALOG_PATH,
    DEFAULT_CONNECT_TIMEOUT_S,
    DEFAULT_MODE,
    DEFAULT_READ_TIMEOUT_S,
    DEFAULT_VNODES,
    Settings,
    load_settings,
)

CUSTOM_VNODES = 64
HEARTBEAT_S = 2.0
DEAD_AFTER_S = 6.0
DEFAULT_N, DEFAULT_W, DEFAULT_R = 3, 2, 2
DEFAULT_MAX_LAG = 100
OUT_OF_RANGE_W = "4"
CUSTOM_READ_TIMEOUT_S = 3.5


def test_defaults_when_only_role_set():
    s = load_settings({"KV_ROLE": "shard"})
    assert s.role == "shard"
    assert s.mode == DEFAULT_MODE
    assert s.shard_id is None
    assert s.catalog_path == DEFAULT_CATALOG_PATH
    assert s.vnodes == DEFAULT_VNODES
    assert s.heartbeat_s == HEARTBEAT_S
    assert s.connect_timeout_s == DEFAULT_CONNECT_TIMEOUT_S
    assert s.read_timeout_s == DEFAULT_READ_TIMEOUT_S


def test_missing_role_raises():
    with pytest.raises(ValueError, match="KV_ROLE"):
        load_settings({})


def test_invalid_mode_raises():
    with pytest.raises(ValueError, match="KV_MODE"):
        load_settings({"KV_ROLE": "shard", "KV_MODE": "bogus"})


def test_numeric_env_parsed(public_key_b64):
    s = load_settings(
        {
            "KV_ROLE": "coordinator",
            "KV_JWT_PUBLIC_KEY": public_key_b64,
            "KV_VNODES": str(CUSTOM_VNODES),
            "KV_READ_TIMEOUT_S": str(CUSTOM_READ_TIMEOUT_S),
        }
    )
    assert s.vnodes == CUSTOM_VNODES
    assert s.read_timeout_s == CUSTOM_READ_TIMEOUT_S


def test_replica_defaults():
    s = Settings(role="shard")
    assert (s.n, s.w, s.r) == (DEFAULT_N, DEFAULT_W, DEFAULT_R)
    assert s.heartbeat_s == HEARTBEAT_S
    assert s.dead_after_s == DEAD_AFTER_S
    assert s.max_lag == DEFAULT_MAX_LAG
    assert s.log_fsync is False
    assert s.catchup is True
    assert s.replica_role == "leader"


def test_quorum_out_of_range_rejected():
    with pytest.raises(ValueError):
        load_settings({"KV_ROLE": "coordinator", "KV_W": OUT_OF_RANGE_W})


def test_bool_env_parsed_and_strict():
    s = load_settings({"KV_ROLE": "shard", "KV_LOG_FSYNC": "TRUE", "KV_CATCHUP": "false"})
    assert s.log_fsync is True
    assert s.catchup is False
    with pytest.raises(ValueError, match="KV_CATCHUP"):
        load_settings({"KV_ROLE": "shard", "KV_CATCHUP": "yes"})
