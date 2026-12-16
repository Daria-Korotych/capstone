import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, get_args

Role = Literal["coordinator", "shard"]
Mode = Literal["single", "sharded"]
ReplicaRole = Literal["leader", "follower"]
ROLE_COORDINATOR: Role = "coordinator"

ENV_PREFIX = "KV_"
# ADR-0006: virtual nodes per shard on the hash ring.
DEFAULT_VNODES = 200
DEFAULT_MODE: Mode = "sharded"
DEFAULT_CATALOG_PATH = Path("/data/catalog.json")
DEFAULT_RING_STATE_PATH = Path("/data/ring.json")
DEFAULT_VERSION = "dev"
DEFAULT_HEARTBEAT_S = 2.0
DEFAULT_DATA_DIR = Path("/data")
DEFAULT_DEAD_AFTER_S = 6.0
DEFAULT_N = 3
DEFAULT_W = 2
DEFAULT_R = 2
DEFAULT_REPLICATE_TIMEOUT_S = 1.0
DEFAULT_MAX_LAG = 100
DEFAULT_CONNECT_TIMEOUT_S = 0.5
DEFAULT_READ_TIMEOUT_S = 2.0
DEFAULT_HTTP_POOL_SIZE = 40


@dataclass(frozen=True)
class Settings:
    role: Role
    mode: Mode = DEFAULT_MODE
    shard_id: str | None = None
    advertise_url: str | None = None
    coordinator_url: str | None = None
    catalog_path: Path = DEFAULT_CATALOG_PATH
    vnodes: int = DEFAULT_VNODES
    heartbeat_s: float = DEFAULT_HEARTBEAT_S
    connect_timeout_s: float = DEFAULT_CONNECT_TIMEOUT_S
    read_timeout_s: float = DEFAULT_READ_TIMEOUT_S
    replica_id: str | None = None
    replica_role: ReplicaRole = "leader"
    data_dir: Path = DEFAULT_DATA_DIR
    dead_after_s: float = DEFAULT_DEAD_AFTER_S
    n: int = DEFAULT_N
    w: int = DEFAULT_W
    r: int = DEFAULT_R
    replicate_timeout_s: float = DEFAULT_REPLICATE_TIMEOUT_S
    max_lag: int = DEFAULT_MAX_LAG
    log_fsync: bool = False
    catchup: bool = True
    http_pool_size: int = DEFAULT_HTTP_POOL_SIZE
    # One base64 line (DER of the Ed25519 public key); None leaves /tables open (tests only).
    jwt_public_key: str | None = None
    ring_shards: tuple[str, ...] = ()
    ring_state_path: Path = DEFAULT_RING_STATE_PATH
    version: str = DEFAULT_VERSION
    built_at: str = DEFAULT_VERSION


def _choice(
    env: Mapping[str, str], name: str, allowed: tuple[str, ...], default: str | None
) -> str:
    value = env.get(ENV_PREFIX + name, default)
    if value not in allowed:
        raise ValueError(f"{ENV_PREFIX}{name} must be one of {allowed}, got {value!r}")
    return value


def _csv(raw: str) -> tuple[str, ...]:
    return tuple(item for item in (part.strip() for part in raw.split(",")) if item)


def _bool(raw: str, name: str) -> bool:
    if raw.lower() not in ("true", "false"):
        raise ValueError(f"{ENV_PREFIX}{name} must be true or false, got {raw!r}")
    return raw.lower() == "true"


def load_settings(env: Mapping[str, str] = os.environ) -> Settings:
    def opt(name: str, cast=str, default=None):
        raw = env.get(ENV_PREFIX + name)
        return default if raw is None else cast(raw)

    settings = Settings(
        role=_choice(env, "ROLE", get_args(Role), None),
        mode=_choice(env, "MODE", get_args(Mode), DEFAULT_MODE),
        shard_id=opt("SHARD_ID"),
        advertise_url=opt("ADVERTISE_URL"),
        coordinator_url=opt("COORDINATOR_URL"),
        catalog_path=opt("CATALOG_PATH", Path, DEFAULT_CATALOG_PATH),
        vnodes=opt("VNODES", int, DEFAULT_VNODES),
        heartbeat_s=opt("HEARTBEAT_S", float, DEFAULT_HEARTBEAT_S),
        connect_timeout_s=opt("CONNECT_TIMEOUT_S", float, DEFAULT_CONNECT_TIMEOUT_S),
        read_timeout_s=opt("READ_TIMEOUT_S", float, DEFAULT_READ_TIMEOUT_S),
        replica_id=opt("REPLICA_ID"),
        replica_role=_choice(env, "REPLICA_ROLE", get_args(ReplicaRole), "leader"),
        data_dir=opt("DATA_DIR", Path, DEFAULT_DATA_DIR),
        dead_after_s=opt("DEAD_AFTER_S", float, DEFAULT_DEAD_AFTER_S),
        n=opt("N", int, DEFAULT_N),
        w=opt("W", int, DEFAULT_W),
        r=opt("R", int, DEFAULT_R),
        replicate_timeout_s=opt("REPLICATE_TIMEOUT_S", float, DEFAULT_REPLICATE_TIMEOUT_S),
        max_lag=opt("MAX_LAG", int, DEFAULT_MAX_LAG),
        log_fsync=opt("LOG_FSYNC", lambda v: _bool(v, "LOG_FSYNC"), False),
        catchup=opt("CATCHUP", lambda v: _bool(v, "CATCHUP"), True),
        http_pool_size=opt("HTTP_POOL_SIZE", int, DEFAULT_HTTP_POOL_SIZE),
        jwt_public_key=opt("JWT_PUBLIC_KEY"),
        ring_shards=opt("RING_SHARDS", _csv, ()),
        ring_state_path=opt("RING_STATE_PATH", Path, DEFAULT_RING_STATE_PATH),
        version=opt("VERSION", str, DEFAULT_VERSION),
        built_at=opt("BUILT_AT", str, DEFAULT_VERSION),
    )
    for name in ("w", "r"):
        if not 1 <= getattr(settings, name) <= settings.n:
            raise ValueError(f"{ENV_PREFIX}{name.upper()} must be within 1..N ({settings.n})")
    if settings.http_pool_size < 1:
        raise ValueError(f"{ENV_PREFIX}HTTP_POOL_SIZE must be >= 1")
    if settings.role == ROLE_COORDINATOR and not settings.jwt_public_key:
        raise ValueError(f"{ENV_PREFIX}JWT_PUBLIC_KEY is required for the coordinator")
    if (
        settings.role == ROLE_COORDINATOR
        and settings.mode == "sharded"
        and not settings.ring_shards
    ):
        raise ValueError(f"{ENV_PREFIX}RING_SHARDS is required for a sharded coordinator")
    return settings
