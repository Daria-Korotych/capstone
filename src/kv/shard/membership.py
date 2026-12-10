from dataclasses import dataclass, fields
from typing import Literal


@dataclass(frozen=True)
class ReplicaInfo:
    replica_id: str
    url: str
    role: Literal["leader", "follower"]
    alive: bool
    last_offset: int

    @classmethod
    def from_json(cls, d: dict) -> "ReplicaInfo":
        """Unknown keys are ignored: the coordinator's view carries extra lag fields."""
        return cls(**{f.name: d[f.name] for f in fields(cls)})


class Membership:
    """The shard's replica set as last reported by the coordinator."""

    def __init__(self) -> None:
        self._replicas: list[ReplicaInfo] = []
        self.seen = False

    def update(self, replicas: list[ReplicaInfo]) -> None:
        self._replicas = list(replicas)
        self.seen = True

    def leader(self) -> ReplicaInfo | None:
        return next((r for r in self._replicas if r.role == "leader" and r.alive), None)

    def followers(self, exclude_id: str) -> list[ReplicaInfo]:
        return [
            r
            for r in self._replicas
            if r.role == "follower" and r.alive and r.replica_id != exclude_id
        ]
