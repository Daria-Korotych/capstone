import json
import os
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Literal

from kv.ring import HashRing

MigrationState = Literal["idle", "running", "failed"]
TMP_SUFFIX = ".tmp"


@dataclass
class MigrationStatus:
    state: MigrationState = "idle"
    copied: int = 0
    skipped: int = 0
    total: int = 0
    started_at: str | None = None
    finished_at: str | None = None
    error: str | None = None


class MigrationRunning(Exception):
    """begin() was called while a migration is still running."""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _ring_of(shards: tuple[str, ...], vnodes: int) -> HashRing:
    ring = HashRing(vnodes)
    for shard in shards:
        ring.add(shard)
    return ring


class RingState:
    """Explicit ring membership (ADR-0020): `shards` routes, `previous` lives while data moves.

    Every state change except `count` is persisted, so a restart sees an unfinished migration.
    """

    def __init__(self, path: Path, initial: tuple[str, ...], vnodes: int) -> None:
        self._path = path
        self._vnodes = vnodes
        self._lock = Lock()
        self._shards = initial
        self._previous: tuple[str, ...] | None = None
        self._status = MigrationStatus()
        if path.exists():
            saved = json.loads(path.read_text())
            self._shards = tuple(saved["shards"])
            self._previous = None if saved["previous"] is None else tuple(saved["previous"])
            self._status = MigrationStatus(**saved["migration"])
        self._ring = _ring_of(self._shards, vnodes)
        self._previous_ring = None if self._previous is None else _ring_of(self._previous, vnodes)

    @property
    def shards(self) -> tuple[str, ...]:
        return self._shards

    @property
    def previous(self) -> tuple[str, ...] | None:
        return self._previous

    @property
    def status(self) -> MigrationStatus:
        with self._lock:
            return replace(self._status)

    def owner(self, key: str) -> str:
        """Raises EmptyRingError when `shards` is empty."""
        with self._lock:
            return self._ring.node_for(key)

    def previous_owner(self, key: str) -> str | None:
        with self._lock:
            return None if self._previous_ring is None else self._previous_ring.node_for(key)

    def begin(self, new: tuple[str, ...]) -> None:
        with self._lock:
            if self._status.state == "running":
                raise MigrationRunning
            # After a failed migration the old `previous` still holds uncopied keys.
            previous = self._shards if self._previous is None else self._previous
            self._previous, self._previous_ring = previous, _ring_of(previous, self._vnodes)
            self._shards, self._ring = new, _ring_of(new, self._vnodes)
            self._status = MigrationStatus(state="running", started_at=_now())
            self._save()

    def count(self, copied: int = 0, skipped: int = 0, total: int = 0) -> None:
        with self._lock:
            self._status.copied += copied
            self._status.skipped += skipped
            self._status.total += total

    def finish(self) -> None:
        with self._lock:
            self._previous = self._previous_ring = None
            self._status.state = "idle"
            self._status.finished_at = _now()
            self._save()

    def fail(self, error: str) -> None:
        with self._lock:
            self._status.state = "failed"
            self._status.error = error
            self._status.finished_at = _now()
            self._save()

    def to_json(self) -> dict:
        with self._lock:
            return self._json()

    def _json(self) -> dict:
        return {
            "shards": list(self._shards),
            "previous": None if self._previous is None else list(self._previous),
            "migration": asdict(self._status),
        }

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(self._path.name + TMP_SUFFIX)
        tmp.write_text(json.dumps(self._json()))
        os.replace(tmp, self._path)
