# AI critique (M4)

M4 was built task by task by AI implementers, each task reviewed by a separate AI reviewer, with the controller and the operator ruling on findings. This page lists what the AI got wrong, how it was caught, and the status of the three M3 critique items carried into M4.

## Verdict

- All 12 items below were caught before merge: 9 by an independent AI review, 2 only by running the demo, 1 by the implementer's own test. Self-review missed the 9.
- The two most expensive mistakes were in the spec, not the code: a detection bound and a demo action that the real system contradicted.
- All three M3 carry-overs are still open. HLC narrows the offset-reuse bug; it does not fix it.

## What the AI got wrong

| # | Mistake | Caught by | Fix |
|---|---|---|---|
| 1 | Raw pk in logs: httpx logs every request URL at INFO, and the URL carries the key | the implementer's own no-pk log test, RED during development (T2) | `httpx`/`httpcore` held at WARNING (`bd74b0e`) |
| 2 | Same leak again in the MCP process, plus pk in the coordinator's error detail logged at INFO; the test guarding it failed alone and passed in the full suite (order-dependent) | review (T6), controller reproduced the isolation failure | `2752d3b`, `a3b60da` |
| 3 | Client `X-Trace-Id` trusted as-is: copied into every log line and forwarded to every replica (log injection, unbounded size) | review, Important (T2) | `[A-Za-z0-9._-]{1,64}` or a fresh uuid (`b2edde9`) |
| 4 | uvicorn's own loggers bypassed the JSON formatter: plain-text lines, could carry the path | review, Important (T2) | propagate to the JSON handler (`b2edde9`) |
| 5 | HLC read-repair test passed with and without the fix it was meant to prove | re-review (T1) | test rewritten to discriminate, RED shown (`d11f41c`) |
| 6 | MCP tools: a pk of `./..` escaped the item route; `mcp` dependency unpinned | review, Important (T6) | item routes only, `mcp>=2.3,<3` (`2752d3b`) |
| 7 | Spec R3 detection bound "≤ ~36 s" ignored that Grafana evaluates every 10 s, so `for: 15s` costs two evaluations (20 s). Compose demo measured 39 s, "over budget" | the demo itself (T7), controller ruling | bound is ≤ ~41 s; [ADR-0016](../adr/0016-observability-stack.md), OpenSpec, demo script |
| 8 | Spec R11 lag demo (restart a follower with `KV_CATCHUP=false`) produces no lag: the leader re-sends the gap on the next write | the implementer ran it and saw lag 0 (T7) | demo cuts leader → follower traffic with iptables; OpenSpec scenario updated |
| 9 | Alert config tests did not pin expressions or thresholds per rule and panel; panel 4 mixed units | review, Important (T7) | `2425206`. The Grafana screenshot still shows panel 4's axis at 0–10000 %: open |
| 10 | `trace.sh`: substring match returned lines of other traces; first live run returned nothing because `|| true` hid a `docker` permission error | review, Important (T8); live run (T8) | exact `trace_id` match with `jq`, `sudo docker`, docker failure fails the host (`8adb140`, `b265164`) |
| 11 | ADR-0016 pool table claimed "no trend", contradicted by its own t32 numbers; the selection criterion silently moved from "conntrack full" to "connection churn" | review, Important (T9) | conclusion split t8 / t32, criterion stated (`ebf63d7`) |
| 12 | Read-fallback test asserted 2 fallbacks over 3 reads; spec R9 asks for one read, one fallback | review (T4) | test pinned to the spec shape (`6fc0bfe`) |

Process slips, not product bugs:

- An implementer ran a bare `git stash` in a shared worktree (T2). Restored, stash list verified empty.
- JWT on `/tables/*` broke the M3 demo scripts with 401 (T5). The implementer flagged it; fixed in the same task because later tasks reuse them.

## M3 carry-overs

| M3 item | Status | Evidence in code |
|---|---|---|
| Offset reuse after a leader host crash; read repair plants an entry that is in no log | **Open, narrowed.** Comparisons now use `(hlc, replica_id)`, so a re-issued offset gets a fresh, larger HLC and wins over the phantom while the wall clock moves forward. The offset itself is still reused, the phantom stays readable until overwritten or the follower restarts, and a clock step back can let the phantom win. No leader epoch; `KV_LOG_FSYNC` still defaults to false | `src/kv/shard/replica.py` `write` (offset = `last_offset + 1`), `src/kv/settings.py` `log_fsync` |
| Read repair bypasses the log | **Open.** `repair()` still writes to the store only ("the log stays a pure copy"); it now observes the HLC | `src/kv/shard/replica.py` `repair` |
| Catch-up and recovery inside the heartbeat loop | **Open.** The loop still awaits `on_tick` (follower `catch_up`, leader `recover`) before sleeping, so a catch-up longer than 6 s marks a healthy replica dead. `recover` still needs all `n-1` followers alive | `src/kv/shard/heartbeat.py` `heartbeat_loop`, `src/kv/shard/follower.py` `follower_tick`, `src/kv/shard/leader.py` `recover` |

- Why not fixed in M4: the M3 critique response planned epoch, log-based repair and async catch-up for M4 "together with HLC"; the M4 spec took HLC (R6) but none of the three, and the builder kept to the spec's scope.
- Next: leader epoch + repair through the log before M5 moves keys between shards; catch-up as its own task so heartbeats keep running.
- Partly visible now: a stalled catch-up shows as `ReplicaDown` flapping on a replica whose process is up ([runbook](runbook.md)).
