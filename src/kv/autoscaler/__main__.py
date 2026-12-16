"""Scale shard-2 between 0 and 1 instance per ASG on the HighP99 expression (spec R4, ADR-0019).

Runbook: never run the controller during a deploy; with shard-2 up a deploy breaks the 9-EC2 cap.
After a failed action --loop stops and nothing is terminated: a human looks before restarting it.

Env: KV_URL, KV_TOKEN (scripts/m4/issue-token.sh autoscaler admin "*" 10800), KV_SHARD2_ASGS
(comma-separated, stack output Shard2AsgNames), KV_PROM_URL (--loop only), AWS_REGION.
"""

import argparse
import fcntl
import json
import logging
import os
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import fields
from datetime import UTC, datetime
from pathlib import Path

import httpx

from kv.autoscaler.actions import MIGRATION_TIMEOUT_S, READY_TIMEOUT_S, Actions, Boto3Asg
from kv.autoscaler.policy import Policy, Thresholds
from kv.autoscaler.prom import p99_ms

ACTIONS = ("scale_up", "scale_down", "rebalance")
OK, FAILED, SKIPPED, ERROR = "ok", "failed", "skipped", "error"
LOCKED_EXIT, FAILED_EXIT = 2, 1
LOCK_FILE = Path.home() / ".cache/kv/autoscaler.lock"
LOG_DIR = Path("docs/m5/evidence")
INTERVAL_S = 30.0
REQUEST_TIMEOUT_S = 10.0
# The coordinator drops a laptop connect every few minutes even when idle (sandbox, M5):
# one dropped connect must not reset a 10-minute window.
OBSERVE_ATTEMPTS, OBSERVE_RETRY_S = 3, 2.0
IDLE, MIGRATION_FAILED = "idle", "failed"

Log = Callable[[dict], None]
logger = logging.getLogger(__name__)


@contextmanager
def locked(path: Path) -> Iterator[bool]:
    """Yields whether this process holds the action lock; held only for one action."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True


def run(name: str, actions, lock: Path) -> tuple[str, str]:
    with locked(lock) as held:
        if not held:
            return SKIPPED, f"lock {lock} held by another action"
        try:
            getattr(actions, name)()
        except Exception as e:  # any failure stops the controller before a further step
            return FAILED, f"{type(e).__name__}: {e}"
    return OK, ""


def entry(action, p99, shards, reason, result) -> dict:
    ts = datetime.now(UTC).isoformat(timespec="seconds")
    return dict(ts=ts, action=action, p99_ms=p99, shards=shards, reason=reason, result=result)


def observe_once(kv: httpx.Client, prom: httpx.Client) -> tuple[float | None, int, dict]:
    p99 = p99_ms(prom)
    shards = len(kv.get("/health").raise_for_status().json()["ring"])
    return p99, shards, kv.get("/ring").raise_for_status().json()["migration"]


def observe(
    kv: httpx.Client, prom: httpx.Client, sleep: Callable[[float], None]
) -> tuple[float | None, int, dict]:
    """p99, ring size and migration; a transport error is retried, anything else raises."""
    for attempt in range(1, OBSERVE_ATTEMPTS):
        try:
            return observe_once(kv, prom)
        except httpx.TransportError as e:
            logger.warning("observe: %s: %s, retry %d", type(e).__name__, e, attempt)
            sleep(OBSERVE_RETRY_S)
    return observe_once(kv, prom)


def tick(
    policy: Policy,
    kv: httpx.Client,
    prom: httpx.Client,
    actions,
    lock: Path,
    log: Log,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """One observation and at most one action; False means stop and wait for a human."""
    try:
        p99, shards, migration = observe(kv, prom, sleep)
    except (httpx.HTTPError, KeyError, ValueError) as e:  # unknown state is not "low"
        policy.reset()
        log(entry(None, None, None, f"observe: {type(e).__name__}: {e}", ERROR))
        return True
    state = migration["state"]
    if state == MIGRATION_FAILED:  # a human decides: rebalance or investigate
        log(entry(None, p99, shards, f"migration failed: {migration.get('error')}", ERROR))
        return False
    action = policy.decide(clock(), p99, shards, migrating=state != IDLE)
    if action is None:
        return True
    t = policy.t
    why = (
        f"p99 > {t.up_ms} ms for {t.up_for_s:.0f}s"
        if action == "scale_up"
        else f"p99 < {t.down_ms} ms or no data for {t.down_for_s:.0f}s"
    )
    result, detail = run(action, actions, lock)
    log(entry(action, p99, shards, f"{why}; {detail}" if detail else why, result))
    if result == OK:
        policy.done(clock())
    return result != FAILED


def parse(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="python -m kv.autoscaler",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--loop", action="store_true", help="decide every --interval-s")
    mode.add_argument("--do", choices=ACTIONS, help="run one action now (approve.sh)")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    p.add_argument("--log-file", type=Path, default=LOG_DIR / f"autoscaler-{stamp}.jsonl")
    p.add_argument("--lock-file", type=Path, default=LOCK_FILE)
    p.add_argument("--interval-s", type=float, default=INTERVAL_S)
    p.add_argument("--ready-timeout-s", type=float, default=READY_TIMEOUT_S)
    p.add_argument("--migration-timeout-s", type=float, default=MIGRATION_TIMEOUT_S)
    for f in fields(Thresholds):
        p.add_argument(f"--{f.name.replace('_', '-')}", type=type(f.default), default=f.default)
    return p.parse_args(argv)


def connect(args: argparse.Namespace) -> tuple[httpx.Client, httpx.Client | None, Actions]:
    env = os.environ
    missing = [k for k in ("KV_URL", "KV_TOKEN", "KV_SHARD2_ASGS") if not env.get(k)]
    if args.loop and not env.get("KV_PROM_URL"):
        missing.append("KV_PROM_URL")
    if missing:
        sys.exit(f"missing env: {', '.join(missing)}")
    kv = httpx.Client(
        base_url=env["KV_URL"],
        headers={"Authorization": f"Bearer {env['KV_TOKEN']}"},
        timeout=REQUEST_TIMEOUT_S,
    )
    prom = (
        httpx.Client(base_url=env["KV_PROM_URL"], timeout=REQUEST_TIMEOUT_S) if args.loop else None
    )
    import boto3  # ops extra; imported here so the module loads without it

    asg = Boto3Asg(boto3.Session(region_name=env.get("AWS_REGION")))
    names = [n.strip() for n in env["KV_SHARD2_ASGS"].split(",") if n.strip()]
    actions = Actions(
        kv,
        asg,
        names,
        ready_timeout_s=args.ready_timeout_s,
        migration_timeout_s=args.migration_timeout_s,
    )
    return kv, prom, actions


def file_log(path: Path) -> Log:
    path.parent.mkdir(parents=True, exist_ok=True)

    def log(e: dict) -> None:
        line = json.dumps(e)
        print(line, flush=True)
        with open(path, "a") as f:
            f.write(line + "\n")

    return log


def main(argv: list[str] | None = None) -> None:
    args = parse(argv)
    log = file_log(args.log_file)
    kv, prom, actions = connect(args)
    if args.do:
        result, detail = run(args.do, actions, args.lock_file)
        reason = f"manual --do; {detail}" if detail else "manual --do"
        log(entry(args.do, None, None, reason, result))
        sys.exit({OK: 0, SKIPPED: LOCKED_EXIT}.get(result, FAILED_EXIT))
    t = Thresholds(**{f.name: getattr(args, f.name) for f in fields(Thresholds)})
    policy = Policy(t)
    while tick(policy, kv, prom, actions, args.lock_file, log):
        time.sleep(args.interval_s)
    sys.exit(FAILED_EXIT)


if __name__ == "__main__":
    main()
