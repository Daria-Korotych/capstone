# AI critique (M5)

M5 was built task by task by AI implementers, each task reviewed by a separate AI reviewer, with the controller and the operator ruling on findings; then one sandbox session ran the real thing. This page lists what the AI got wrong, how it was caught, and what is still open.

## Verdict

- Every data-safety mistake below was caught before the sandbox: 8 by independent review, 2 flagged by the implementer, each settled by a controller ruling. The anti-goal "no key loss" decided every ruling where it conflicted with the plan's literal wording.
- Review could not catch what only a real network shows: 2 controller bugs surfaced in the sandbox, and both fixes first blamed the wrong cause.
- The biggest design risk was in the spec and came true: the second shard barely lowers p99, consistent with one coordinator being the bottleneck ([benchmark](benchmark.md)).

## What the AI got wrong

| # | Mistake | Caught by | Fix |
|---|---|---|---|
| 1 | Plan: on `PUT /ring` set `previous ← shards` unconditionally; after a failed migration a retry would forget the shard whose keys were never copied | implementer, flagged as a concern (T2), controller ruling | keep the existing `previous` on retry (`98c8a94`) |
| 2 | Import retry after a failed quorum saw equal keys, counted them `skipped` and answered 200 without any follower: a migration could purge the source with the copy on one replica | review (T4) | equal-key entries replicate again (`d5a42f2`) |
| 3 | `purge` with an empty set, or one omitting the replica's own shard, would wipe a shard | review (T4), controller ruling | 400 for both (`d5a42f2`) |
| 4 | Plan and spec settle pause `2 × replicate_timeout` is shorter than a write already in flight to the old owner (pool wait + connect + write): an acknowledged write could be lost | review, Important (T5) | `max(2 × replicate_timeout, connect + 2 × read timeout)`, ~4.5 s longer, in [ADR-0020](../adr/0020-rebalancing-algorithm.md) (`3af565a`) |
| 5 | A new `PUT /ring` chained after a migration while its purge still ran: a purge computed from the old ring would drop keys the new ring had routed there | review (T5) | 409 until the purge ends (`3af565a`); callers wait and retry |
| 6 | Coordinator restart resumed the migration before any heartbeat arrived: empty registry → `failed` on every normal restart | implementer concern (T5), ruling | wait up to 30 s for leaders before resuming (`3af565a`) |
| 7 | Deploy and verify counted shards in the registry, not the ring; a deploy at 2 shards would scale shard-2 to 0 with its keys; a `describe-stacks` error read as "no stack" | review (T6) | deploy refuses while shard-2 is in the ring; registry vs ring split; errors abort (`5d2aa3a`) |
| 8 | Controller treated a Prometheus fetch error as "no data" = low p99: scale-down right after an outage | review (T8), ruling | skip the tick and reset windows (`b3a4689`) |
| 9 | Controller waited for migration with the 10 min ASG boot timeout: a migration under load would fail the action | review (T8), ruling | separate `migration_timeout_s` 1800 (`b3a4689`) |
| 10 | Proposals: NaN in evidence (invalid JSON), non-atomic writes, one unset `.mcp.json` variable broke the whole file | review (T9) | null for no data, temp file + hard link, `:-` defaults (`994370c`) |
| 11 | One `ConnectTimeout` during `scale_up` under 32 threads killed the action after shard-2 was already up; ring stayed at 1, shard-2 left running | sandbox, first gradual run | retry transport errors within the action deadline (`d5aaea1`) |
| 12 | Every observation error reset the policy windows; with a drop every 2–9 min the 10 min scale-down window never completed (spike profile scaled down by hand) | sandbox, spike run | retry observation 3× within a tick (`280d5c2`) |
| 13 | Both sandbox fixes diagnosed "the single coordinator drops connects". The main cause was the operator's public IP rotating between addresses of the provider's pool, while SGs allow one deploy-time /32 | the operator, after the session | diagnosis corrected in [benchmark](benchmark.md#caveats) and the [runbook](runbook.md#laptop-calls-time-out); the retries stay (they are correct either way) |

Process slips, not product bugs:

- T10 (approval gate) skipped the RED run; the reviewer checked that its tests discriminate.
- `scaling-bench.sh` and `shard2.sh` were not run through shellcheck.
- The ops agent once quoted a PromQL query in its evidence that differed from the one it ran, and said so itself ([ops-demo](evidence/ops-demo.md)); `approve.sh`'s evidence re-check is the guard for exactly this.

## Open items

| Item | Status | Where |
|---|---|---|
| Crash between `executing` and the final save leaves a proposal stuck | Open; manual reset in the [runbook](runbook.md#proposal-stuck-in-executing) | `src/kv/autoscaler/approve.py` |
| Two proposals for the same action in the same second collide; the second needs a retry | Open | `src/kv/opsmcp/server.py` |
| Action retries cover transport errors only; a 5xx `HTTPStatusError` still fails the action | Open (fails safe: stop, no termination) | `src/kv/autoscaler/actions.py` |
| Import fsyncs per entry under the write lock | Open (perf; migration ~2 min under load) | `src/kv/shard/replica.py` |
| Coordinator shutdown cancels the migrator without awaiting it | Open (the rerun on restart is idempotent) | `src/kv/coordinator/` |
| M3 carry-overs: offset reuse after a leader crash, read repair outside the log, catch-up inside the heartbeat loop | **Still open**, unchanged since [M4 critique](../m4/ai-critique.md). | `src/kv/shard/replica.py`, `src/kv/shard/heartbeat.py` |

- Why the M3 items stayed: the M5 spec did not take them (scope rule: do exactly what the spec lists). M4 critique recommended a leader epoch before keys move between shards; that advice was not followed and stays the first item for the next milestone.
