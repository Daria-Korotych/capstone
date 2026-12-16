"""Human approval gate for ops-agent proposals (R5): show, re-check the evidence, ask, execute."""

import json
import math
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable
from contextlib import ExitStack, suppress
from datetime import UTC, datetime
from pathlib import Path

import httpx

from kv.opsmcp.server import (
    ACTION_NONE,
    CREATED_AT_FORMAT,
    DEFAULT_PROPOSALS_DIR,
    PROM_URL_ENV,
    PROPOSAL_SUFFIX,
    PROPOSALS_DIR_ENV,
    QUERY_PATH,
    QUERY_TIMEOUT,
    STATUS_PROPOSED,
    TMP_SUFFIX,
)

MISMATCH_TOLERANCE = 0.2
TOLERANCE_FLOOR = 1e-9
REQUEST_TIMEOUT_S = 10.0
YES = "y"
STATUS_EXECUTING = "executing"
STATUS_EXECUTED = "executed"
STATUS_FAILED = "failed"
STATUS_REJECTED = "rejected"
EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_USAGE = 2
PROMPT = "Execute? [y/N] "
MISMATCH_MARK = "MISMATCH"
NO_DATA = "no data"
SCALAR_RESULT_TYPES = {"scalar", "string"}
Row = tuple[str, float | None, float | None, bool]


def live_value(prom: httpx.Client, query: str) -> float | None:
    """Instant value of `query`; the max across series of a vector. NaN or empty result is None."""
    r = prom.get(QUERY_PATH, params={"query": query, "timeout": QUERY_TIMEOUT})
    r.raise_for_status()
    data = r.json()["data"]
    if data["resultType"] in SCALAR_RESULT_TYPES:
        values = [float(data["result"][1])]
    elif data["resultType"] == "vector":
        values = [float(s["value"][1]) for s in data["result"]]
    else:
        raise ValueError(f"unsupported result type {data['resultType']}")
    values = [v for v in values if not math.isnan(v)]
    return max(values, default=None)


def is_mismatch(quoted: float | None, live: float | None) -> bool:
    if quoted is None or live is None:
        return quoted is not live
    return abs(live - quoted) > MISMATCH_TOLERANCE * max(abs(quoted), TOLERANCE_FLOOR)


def check_evidence(prom: httpx.Client, evidence: list[dict]) -> list[Row]:
    """(query, quoted, live, mismatch); a failing query gives live None and prints the error."""
    rows = []
    for item in evidence:
        query, quoted = item["query"], item["value"]
        try:
            live = live_value(prom, query)
        except (httpx.HTTPError, ValueError, KeyError, IndexError) as error:
            print(printable(f"query failed: {query}: {error}"))
            live = None
        rows.append((query, quoted, live, is_mismatch(quoted, live)))
    return rows


def printable(text: object) -> str:
    """Proposal text is untrusted: a terminal escape could hide a MISMATCH line."""
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode() for c in str(text))


def show_number(value: float | None) -> str:
    return NO_DATA if value is None else f"{value:g}"


def save(path: Path, proposal: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".", suffix=TMP_SUFFIX)
    try:
        with os.fdopen(fd, "w") as file:
            json.dump(proposal, file, ensure_ascii=False, indent=2, allow_nan=False)
        os.replace(tmp, path)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(tmp)


def approve(
    id: str,
    ask: Callable[[str], str] = input,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    prom: httpx.Client | None = None,
    proposals_dir: Path | None = None,
) -> int:
    directory = (
        proposals_dir
        or Path(os.environ.get(PROPOSALS_DIR_ENV) or DEFAULT_PROPOSALS_DIR).expanduser()
    )
    path = directory / f"{Path(id).name}{PROPOSAL_SUFFIX}"
    try:
        proposal = json.loads(path.read_text())
    except (OSError, ValueError) as error:
        print(f"cannot read proposal {id}: {error}")
        return EXIT_REFUSED
    if proposal["status"] != STATUS_PROPOSED:
        print(printable(f"proposal {id} is already {proposal['status']}"))
        return EXIT_REFUSED
    action = proposal["action"]
    print(f"action: {printable(action)}\nreasoning: {printable(proposal['reasoning'])}")
    with ExitStack() as stack:
        if prom is None:
            prom = stack.enter_context(
                httpx.Client(base_url=os.environ[PROM_URL_ENV], timeout=REQUEST_TIMEOUT_S)
            )
        rows = check_evidence(prom, proposal["evidence"])
    for query, quoted, live, mismatch in rows:
        flag = f"  {MISMATCH_MARK}" if mismatch else ""
        print(f"{printable(query)}: quoted {show_number(quoted)}, live {show_number(live)}{flag}")
    if action == ACTION_NONE:
        print("action none is never executed")
        return EXIT_OK
    try:
        answer = ask(PROMPT)
    except (EOFError, KeyboardInterrupt):
        answer = ""
    if answer.strip().lower() != YES:
        proposal["status"] = STATUS_REJECTED
        save(path, proposal)
        return EXIT_OK
    # Marked before running so a second approve of the same file is refused while this one executes.
    proposal.update(approved_by=os.environ.get("USER", ""), status=STATUS_EXECUTING)
    save(path, proposal)
    code = run([sys.executable, "-m", "kv.autoscaler", "--do", action]).returncode
    proposal.update(
        executed_at=datetime.now(UTC).strftime(CREATED_AT_FORMAT),
        result=code,
        status=STATUS_EXECUTED if code == EXIT_OK else STATUS_FAILED,
    )
    save(path, proposal)
    return code


def main() -> None:
    if not os.environ.get(PROM_URL_ENV):
        sys.exit(f"{PROM_URL_ENV} must be set")
    if len(sys.argv) != 2:
        sys.exit("Usage: python -m kv.autoscaler.approve <proposal-id>")
    sys.exit(approve(sys.argv[1]))


if __name__ == "__main__":
    main()
