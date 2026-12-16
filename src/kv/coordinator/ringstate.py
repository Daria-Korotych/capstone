import json
import logging
import os
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Literal

from kv.ring import HashRing

log = logging.getLogger(__name__)

MigrationState = Literal["idle", "running", "failed"]
RUNNING: MigrationState = "running"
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


class MigrationNotRunning(Exception):
    """finish() or fail() was called with no migration running."""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _ring_of(shards: tuple[str, ...], vnodes: int) -> HashRing:
    ring = HashRing(vnodes)
    for shard in shards:
        ring.add(shard)
    return ring


class RingState:
    """Explicit ring membership (ADR-0020): `shards` routes, `previous` lives while data moves.

    `begin` and `finish` are persisted before they take effect in memory, so a restart sees an
    unfinished migration and a failed write changes nothing. `fail` always takes effect in memory.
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
        with self._lock:
            return self._shards

    @property
    def previous(self) -> tuple[str, ...] | None:
        with self._lock:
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
            if self._status.state == RUNNING:
                raise MigrationRunning
            # A retry of the failed set still has to drain the old `previous`. Any other set must
            # drain the failed set instead: it has acknowledged writes since it took over.
            retry = self._previous is not None and set(new) == set(self._shards)
            previous = self._previous if retry else self._shards
            status = MigrationStatus(state=RUNNING, started_at=_now())
            self._save(new, previous, status)
            self._previous, self._previous_ring = previous, _ring_of(previous, self._vnodes)
            self._shards, self._ring = new, _ring_of(new, self._vnodes)
            self._status = status

    def count(self, copied: int = 0, skipped: int = 0, total: int = 0) -> None:
        with self._lock:
            self._status.copied += copied
            self._status.skipped += skipped
            self._status.total += total

    def finish(self) -> None:
        with self._lock:
            status = self._ended(state="idle")
            self._save(self._shards, None, status)
            self._previous = self._previous_ring = None
            self._status = status

    def fail(self, error: str) -> None:
        with self._lock:
            status = self._ended(state="failed", error=error)
            self._status = status
            try:
                self._save(self._shards, self._previous, status)
            except OSError as exc:  # the file still says running: a restart resumes the migration
                log.warning("failed migration state not saved: %r", exc)

    def to_json(self) -> dict:
        with self._lock:
            return _json(self._shards, self._previous, self._status)

    def _ended(self, **changes) -> MigrationStatus:
        if self._status.state != RUNNING:
            raise MigrationNotRunning
        return replace(self._status, finished_at=_now(), **changes)

    def _save(
        self, shards: tuple[str, ...], previous: tuple[str, ...] | None, status: MigrationStatus
    ) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(self._path.name + TMP_SUFFIX)
        with tmp.open("w") as f:
            json.dump(_json(shards, previous, status), f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self._path)


def _json(
    shards: tuple[str, ...], previous: tuple[str, ...] | None, status: MigrationStatus
) -> dict:
    return {
        "shards": list(shards),
        "previous": None if previous is None else list(previous),
        "migration": asdict(status),
    }
