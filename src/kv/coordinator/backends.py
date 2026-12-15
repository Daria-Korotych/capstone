from typing import Protocol

from kv.storage import InMemoryStore


class Backend(Protocol):
    """`hlc` is the version of the write that produced the result; None where there is none."""

    async def put(
        self, table: str, pk: str, sk: str | None, item: dict
    ) -> tuple[bool, int | None]: ...
    async def get(self, table: str, pk: str, sk: str | None) -> tuple[dict, int | None] | None: ...
    async def exists(self, table: str, pk: str, sk: str | None) -> bool: ...
    async def delete(self, table: str, pk: str, sk: str | None) -> int | None: ...


class LocalBackend:
    def __init__(self, store: InMemoryStore | None = None) -> None:
        self._store = store or InMemoryStore()

    async def put(self, table: str, pk: str, sk: str | None, item: dict) -> tuple[bool, int | None]:
        return self._store.put(table, pk, sk, item), None

    async def get(self, table: str, pk: str, sk: str | None) -> tuple[dict, int | None] | None:
        item = self._store.get(table, pk, sk)
        return None if item is None else (item, None)

    async def exists(self, table: str, pk: str, sk: str | None) -> bool:
        return self._store.exists(table, pk, sk)

    async def delete(self, table: str, pk: str, sk: str | None) -> int | None:
        self._store.delete(table, pk, sk)
        return None
