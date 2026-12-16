from pathlib import Path

import pytest

from kv.settings import (
    DEFAULT_CATALOG_PATH,
    DEFAULT_CONNECT_TIMEOUT_S,
    DEFAULT_MODE,
    DEFAULT_READ_TIMEOUT_S,
    DEFAULT_RING_STATE_PATH,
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
RING_SHARDS_RAW = "shard-1, shard-2"
RING_SHARDS = ("shard-1", "shard-2")
DEFAULT_VERSION = "dev"
SHARD_ENV = {"KV_ROLE": "shard"}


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
            "KV_RING_SHARDS": RING_SHARDS_RAW,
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


def coord_env(public_key_b64, **extra):
    return {
        "KV_ROLE": "coordinator",
        "KV_MODE": "sharded",
        "KV_JWT_PUBLIC_KEY": public_key_b64,
        **extra,
    }


def test_ring_shards_parsed_from_comma_list(public_key_b64):
    s = load_settings(coord_env(public_key_b64, KV_RING_SHARDS=RING_SHARDS_RAW + ", ,"))
    assert s.ring_shards == RING_SHARDS


def test_sharded_coordinator_requires_ring_shards(public_key_b64):
    with pytest.raises(ValueError, match="KV_RING_SHARDS"):
        load_settings(coord_env(public_key_b64))


def test_single_mode_coordinator_needs_no_ring_shards(public_key_b64):
    s = load_settings(coord_env(public_key_b64, KV_MODE="single"))
    assert s.ring_shards == ()


def test_version_defaults_to_dev():
    s = load_settings(SHARD_ENV)
    assert (s.version, s.built_at) == (DEFAULT_VERSION, DEFAULT_VERSION)
    assert s.ring_state_path == DEFAULT_RING_STATE_PATH


def test_version_and_ring_state_path_from_env():
    s = load_settings(
        {**SHARD_ENV, "KV_VERSION": "abc", "KV_BUILT_AT": "t", "KV_RING_STATE_PATH": "/x/r.json"}
    )
    assert (s.version, s.built_at, s.ring_state_path) == ("abc", "t", Path("/x/r.json"))
