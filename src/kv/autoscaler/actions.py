import logging
import time
from collections.abc import Callable, Sequence
from typing import Protocol

import httpx

REPLICAS = 3  # N: a shard joins the ring only with a leader and N alive replicas
UP_CAPACITY, DOWN_CAPACITY = 1, 0
# A replacement of a dead leader would be an empty instance tagged leader (ADR-0019).
SUSPENDED_PROCESSES = ["ReplaceUnhealthy", "AZRebalance"]
ACCEPTED, CONFLICT = 202, 409
IDLE, FAILED = "idle", "failed"
log = logging.getLogger(__name__)
READY_TIMEOUT_S = 600.0  # shard-2 boot or termination (ADR-0019, until R10 measures it)
MIGRATION_TIMEOUT_S = 1800.0  # copying keys can outlast an instance boot


class ActionFailed(Exception):
    pass


class AsgApi(Protocol):
    def suspend(self, name: str) -> None: ...
    def set_desired(self, name: str, n: int) -> None: ...
    def in_service(self, name: str) -> int: ...


class Boto3Asg:
    def __init__(self, session=None) -> None:
        if session is None:
            import boto3  # ops extra only: the server image never installs it

            session = boto3.Session()
        self._asg = session.client("autoscaling")

    def suspend(self, name: str) -> None:
        self._asg.suspend_processes(AutoScalingGroupName=name, ScalingProcesses=SUSPENDED_PROCESSES)

    def set_desired(self, name: str, n: int) -> None:
        self._asg.set_desired_capacity(AutoScalingGroupName=name, DesiredCapacity=n)

    def in_service(self, name: str) -> int:
        # Every lifecycle state counts: a terminating instance still counts toward the 9-EC2 cap.
        groups = self._asg.describe_auto_scaling_groups(AutoScalingGroupNames=[name])
        return sum(len(g["Instances"]) for g in groups["AutoScalingGroups"])


class Actions:
    """Each action either completes or raises ActionFailed before its next step."""

    def __init__(
        self,
        kv: httpx.Client,
        asg: AsgApi,
        asg_names: Sequence[str],
        shard_id: str = "shard-2",
        ready_timeout_s: float = READY_TIMEOUT_S,
        migration_timeout_s: float = MIGRATION_TIMEOUT_S,
        poll_s: float = 5.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.kv, self.asg, self.asg_names, self.shard_id = kv, asg, asg_names, shard_id
        self.ready_timeout_s, self.migration_timeout_s = ready_timeout_s, migration_timeout_s
        self.poll_s, self.sleep, self.clock = poll_s, sleep, clock

    def scale_up(self) -> None:
        for name in self.asg_names:
            self.asg.suspend(name)  # a half-finished deploy could have left them active
        for name in self.asg_names:
            self.asg.set_desired(name, UP_CAPACITY)
        self._wait(
            self._shard_ready,
            f"{self.shard_id} has no leader with {REPLICAS} alive",
            self.ready_timeout_s,
        )
        shards = self._current()
        self._put_ring([*shards, self.shard_id] if self.shard_id not in shards else shards)
        self._wait_idle()

    def scale_down(self) -> None:
        self._put_ring([s for s in self._current() if s != self.shard_id])
        self._wait_idle()
        for name in self.asg_names:
            self.asg.set_desired(name, DOWN_CAPACITY)
        self._wait(
            lambda: sum(self.asg.in_service(n) for n in self.asg_names) == 0,
            f"{self.shard_id} instances still running",
            self.ready_timeout_s,
        )
        self._wait(self._delete_shard, f"DELETE /shards/{self.shard_id}", self.ready_timeout_s)

    def rebalance(self) -> None:
        self._put_ring(self._current())
        self._wait_idle()

    def _ring(self) -> dict:
        r = self.kv.get("/ring")
        r.raise_for_status()
        return r.json()

    def _current(self) -> list[str]:
        return self._wait(lambda: self._ring()["shards"], "GET /ring", self.migration_timeout_s)

    def _delete_shard(self) -> bool:
        self.kv.delete(f"/shards/{self.shard_id}").raise_for_status()
        return True

    def _shard_ready(self) -> bool:
        r = self.kv.get("/shards")
        r.raise_for_status()
        replicas = next((s["replicas"] for s in r.json() if s["shard_id"] == self.shard_id), [])
        alive = [x for x in replicas if x["alive"]]
        return len(alive) >= REPLICAS and any(x["role"] == "leader" for x in alive)

    def _put_ring(self, shards: list[str]) -> None:
        # 409 also follows an idle migration while its purge still runs: wait, don't fail.
        def accepted() -> bool:
            r = self.kv.put("/ring", json={"shards": shards})
            if r.status_code == CONFLICT:
                return False
            if r.status_code != ACCEPTED:
                raise ActionFailed(f"PUT /ring {shards}: {r.status_code} {r.text}")
            return True

        self._wait(
            accepted, f"PUT /ring {shards}: migration still running", self.migration_timeout_s
        )

    def _wait_idle(self) -> None:
        def idle() -> bool:
            migration = self._ring()["migration"]
            if migration["state"] == FAILED:
                raise ActionFailed(f"migration failed: {migration.get('error')}")
            return migration["state"] == IDLE

        self._wait(idle, "migration not idle", self.migration_timeout_s)

    def _wait[T](self, done: Callable[[], T], reason: str, timeout_s: float) -> T:
        """Poll until done() is truthy; a transport error is one more failed poll, not a failure."""
        deadline, last_error = self.clock() + timeout_s, ""
        while True:
            try:
                result = done()
            except httpx.TransportError as e:  # an overloaded coordinator drops some connects
                last_error = f" ({type(e).__name__}: {e})"
                log.warning("%s: %s: %s, retrying", reason, type(e).__name__, e)
            else:
                if result:
                    return result
                last_error = ""
            if self.clock() >= deadline:
                raise ActionFailed(f"{reason} after {timeout_s:.0f}s{last_error}")
            self.sleep(self.poll_s)
