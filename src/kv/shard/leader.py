import asyncio
from collections.abc import Coroutine

import httpx

from kv.obs.logs import TRACE_HEADER, trace_id
from kv.shard.follower import catch_up
from kv.shard.log import Entry, ReplicationLog
from kv.shard.membership import Membership
from kv.shard.replica import Replica

GAP = 409
PAGE = 1000


class FollowerLink:
    """Pushes entries to one follower; a single sender loop keeps them in offset order."""

    def __init__(self, client: httpx.AsyncClient, url: str, log: ReplicationLog):
        self._client = client
        self._target = f"{url.rstrip('/')}/internal/replicate"
        self._log = log
        self._pending: list[tuple[Entry, asyncio.Future, str | None]] = []
        self._wakeup = asyncio.Event()
        self._task: asyncio.Task | None = None
        # Highest offset the follower confirmed holding, and that entry's leader ts.
        self.acked_offset = 0
        self.acked_ts = 0.0

    async def send(self, entry: Entry) -> None:
        """Resolves once the follower holds entry.offset; raises on transport error."""
        future = asyncio.get_running_loop().create_future()
        self._pending.append((entry, future, trace_id.get(None)))
        self._wakeup.set()
        if self._task is None:
            self._task = asyncio.create_task(self._run())
        await future

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _run(self) -> None:
        while True:
            await self._wakeup.wait()
            self._wakeup.clear()
            batch, self._pending = sorted(self._pending, key=lambda p: p[0].offset), []
            try:
                # Entries of one batch may come from different requests; the first one's id is sent.
                await self._push([entry for entry, _, _ in batch], batch[0][2])
            except Exception as exc:
                for _, future, _ in batch:
                    if not future.done():
                        future.set_exception(exc)
                continue
            last = batch[-1][0]
            if last.offset > self.acked_offset:
                self.acked_offset, self.acked_ts = last.offset, last.ts
            for _, future, _ in batch:
                if not future.done():
                    future.set_result(None)

    async def _push(self, entries: list[Entry], trace: str | None) -> None:
        """POST the batch; on a gap, resend from the follower's last offset until it holds all."""
        target = entries[-1].offset
        # Always set, even empty: the request hook must not substitute this task's stale id.
        headers = {TRACE_HEADER: trace or ""}
        while True:
            resp = await self._client.post(
                self._target, json={"entries": [e.to_json() for e in entries]}, headers=headers
            )
            if resp.status_code != GAP:
                resp.raise_for_status()
            last = resp.json()["last_offset"]
            if resp.status_code == GAP and last < self.acked_offset:
                # The follower lost entries it had acked (restart with a truncated log).
                self.acked_offset = last
                self.acked_ts = self._log.read_after(last - 1, 1)[0].ts if last > 0 else 0.0
            if last >= target:
                return
            entries = self._log.read_after(last, PAGE)


class Replicator:
    """Fans an entry out to all alive followers; one FollowerLink per follower url."""

    def __init__(
        self, client: httpx.AsyncClient, log: ReplicationLog, membership: Membership, self_id: str
    ):
        self._client = client
        self._log = log
        self._membership = membership
        self._self_id = self_id
        self._links: dict[str, FollowerLink] = {}
        # Strong references: sends outlive replicate() and must not be garbage-collected.
        self._tasks: set[asyncio.Task] = set()

    async def replicate(self, entry: Entry, acks_needed: int, timeout_s: float) -> bool:
        sends = [
            self._spawn(self._link(f.url).send(entry))
            for f in self._membership.followers(self._self_id)
        ]
        if acks_needed <= 0:
            return True
        acks = 0
        try:
            for next_done in asyncio.as_completed(sends, timeout=timeout_s):
                try:
                    await next_done
                except Exception:
                    continue
                acks += 1
                if acks >= acks_needed:
                    return True
        except TimeoutError:
            pass
        return False

    def follower_acks(self) -> dict[str, dict]:
        """{replica_id: {"offset", "ts"}} for alive followers this leader has pushed to."""
        return {
            f.replica_id: {"offset": link.acked_offset, "ts": link.acked_ts}
            for f in self._membership.followers(self._self_id)
            if (link := self._links.get(f.url)) is not None
        }

    async def close(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        for link in self._links.values():
            await link.close()

    def _link(self, url: str) -> FollowerLink:
        if url not in self._links:
            self._links[url] = FollowerLink(self._client, url, self._log)
        return self._links[url]

    def _spawn(self, coro: Coroutine) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._forget)
        return task

    def _forget(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not task.cancelled():
            task.exception()  # a failed background send is a non-ack, not an error


async def recover(
    client: httpx.AsyncClient, replica: Replica, membership: Membership, n: int
) -> bool:
    """Leader start (spec R2): pull any tail lost from our log before taking writes.

    Every alive follower is asked: membership offsets may be a heartbeat stale, and reusing
    an offset a follower already holds would count a false ack for a different entry.
    """
    followers = membership.followers(replica.settings.replica_id)
    if len(followers) < n - 1:
        return False
    for follower in followers:
        await catch_up(client, follower.url, replica, PAGE)
    replica.ready = True
    return True
