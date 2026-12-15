from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator

TABLE_NAME_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


class TableDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=TABLE_NAME_PATTERN)
    partition_key: str = Field(min_length=1)
    sort_key: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def keys_differ(self):
        if self.sort_key == self.partition_key:
            raise ValueError("sort_key must differ from partition_key")
        return self


ReplicaRole = Literal["leader", "follower"]


class FollowerAck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    offset: int = Field(ge=0)
    ts: float


class ReplicaHeartbeat(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shard_id: str = Field(min_length=1)
    replica_id: str = Field(min_length=1)
    url: HttpUrl
    role: ReplicaRole
    incarnation: str
    last_offset: int = Field(ge=0)
    last_ts: float
    # Leader only: highest offset each follower acknowledged, by replica_id.
    follower_acks: dict[str, FollowerAck] | None = None
    # Build of the replica's image; None from a replica that predates the field.
    version: str | None = None


class ReplicaView(BaseModel):
    replica_id: str
    url: str
    role: ReplicaRole
    alive: bool
    last_offset: int = Field(ge=0)
    lag_records: int = Field(ge=0)
    lag_seconds: float = Field(ge=0)
    version: str | None = None


class ShardView(BaseModel):
    shard_id: str
    replicas: list[ReplicaView]


class RingUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shards: list[str]
