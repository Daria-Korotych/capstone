from kv.shard.log import Entry


def lww_key(e: Entry) -> tuple[int, str]:
    """Order of writes to one key; equal hlc ties break by replica_id so every node agrees."""
    return (e.hlc, e.replica_id)


def lww(a: Entry, b: Entry) -> Entry:
    return a if lww_key(a) >= lww_key(b) else b
