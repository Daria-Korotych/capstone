import json
import os
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal


@dataclass(frozen=True)
class Entry:
    offset: int
    op: Literal["put", "delete"]
    table: str
    pk: str
    sk: str | None
    item: dict | None
    ts: float
    hlc: int
    replica_id: str

    @property
    def version(self) -> int:
        return self.hlc

    def to_json(self) -> dict:
        return {**asdict(self), "version": self.version}

    @classmethod
    def from_json(cls, d: dict) -> "Entry":
        # M3 logs carry neither hlc nor replica_id; offset keeps their order.
        return cls(
            d["offset"],
            d["op"],
            d["table"],
            d["pk"],
            d.get("sk"),
            d.get("item"),
            d["ts"],
            d.get("hlc", d["offset"]),
            d.get("replica_id", ""),
        )


class LogGapError(Exception):
    def __init__(self, last_offset: int):
        super().__init__(f"log gap after offset {last_offset}")
        self.last_offset = last_offset


class LogCorruptError(ValueError):
    pass


class ReplicationLog:
    """Append-only JSONL log; `_pos[i]` is the byte position of offset i+1."""

    def __init__(self, path: Path, fsync: bool):
        self._path = path
        self._fsync = fsync
        self._pos: list[int] = []
        self._last_ts = 0.0
        self.load()

    @property
    def last_offset(self) -> int:
        return len(self._pos)

    @property
    def last_ts(self) -> float:
        return self._last_ts

    def load(self) -> list[Entry]:
        """Read all entries and truncate a torn trailing line left by a crash."""
        self._pos, self._last_ts = [], 0.0
        entries: list[Entry] = []
        if not self._path.exists():
            return entries
        data = self._path.read_bytes()
        pos = 0
        lines = data.splitlines(keepends=True)
        for i, line in enumerate(lines):
            try:
                if not line.endswith(b"\n"):
                    raise ValueError("torn line")
                entry = Entry.from_json(json.loads(line))
            except (ValueError, KeyError, TypeError) as exc:
                if i < len(lines) - 1:
                    raise LogCorruptError(f"{self._path}: corrupt entry at byte {pos}") from exc
                break
            self._pos.append(pos)
            entries.append(entry)
            pos += len(line)
        if pos < len(data):
            with open(self._path, "r+b") as f:
                f.truncate(pos)
        if entries:
            self._last_ts = entries[-1].ts
        return entries

    def append(self, entries: Sequence[Entry]) -> None:
        for expected, e in enumerate(entries, self.last_offset + 1):
            if e.offset != expected:
                raise LogGapError(self.last_offset)
        if not entries:
            return
        with open(self._path, "ab") as f:
            pos = f.tell()
            for e in entries:
                line = (json.dumps(e.to_json(), ensure_ascii=False) + "\n").encode()
                f.write(line)
                self._pos.append(pos)
                pos += len(line)
            f.flush()
            if self._fsync:
                os.fsync(f.fileno())
        self._last_ts = entries[-1].ts

    def read_after(self, offset: int, limit: int = 1000) -> list[Entry]:
        if offset >= self.last_offset:
            return []
        out: list[Entry] = []
        with open(self._path, "rb") as f:
            f.seek(self._pos[offset])
            for line in f:
                out.append(Entry.from_json(json.loads(line)))
                if len(out) == limit:
                    break
        return out
