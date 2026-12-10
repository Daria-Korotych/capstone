from collections.abc import Sequence

from kv.settings import Settings
from kv.shard.log import Entry, LogGapError, ReplicationLog
from kv.storage import VersionedStore


class Replica:
    """A shard replica: durable log plus the versioned state built from it."""

    def __init__(self, settings: Settings, log: ReplicationLog, store: VersionedStore):
        self.settings = settings
        self.log = log
        self.store = store
        self.reads = 0
        # Leaders become ready after recovery (Task 5); followers have nothing to recover.
        self.ready = settings.replica_role == "follower"

    def load(self) -> None:
        for entry in self.log.load():
            self.store.apply(entry)

    def apply_entries(self, entries: Sequence[Entry]) -> int:
        """Append and apply in-order entries; already-held offsets are skipped."""
        fresh = [e for e in entries if e.offset > self.log.last_offset]
        if fresh and fresh[0].offset != self.log.last_offset + 1:
            raise LogGapError(self.log.last_offset)
        self.log.append(fresh)
        for entry in fresh:
            self.store.apply(entry)
        return self.log.last_offset

    def repair(self, entry: Entry) -> bool:
        """Read repair: update state only; the log stays a pure copy of the leader's."""
        return self.store.apply(entry)
