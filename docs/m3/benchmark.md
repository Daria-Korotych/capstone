# M3 benchmark: replication (N=3) against the M2 baseline

Run 2026-12-10 (UTC), image `e1c1ad863714e646f505e5988caafbe0b99c19ff`. Raw output: [evidence/bench/20261210T200652Z/](evidence/bench/20261210T200652Z/).

- **Measured, 0 errors:** load, A t1, A t8 at W2/R2. A t8 at W1/R3 and W3/R1. C t8 at W2/R2. Every `Return=OK` count equals its `Operations` count. No `Return=ERROR` line. No coordinator 5xx in any run with a log dump.
- **Failed:** A t32 at W2/R2. Killed at the 1800 s run timeout with no YCSB summary. The cause is the coordinator host's conntrack table (§6).
- **Not measured:** C t1 and C t32. Session time ran out after the t32 timeout.

## 1. Result: M2 vs M3 at W2/R2

Latency in ms. Throughput in ops/s. 200 000 operations per run (load: 100 000 inserts).

| Run | M2 throughput | M3 throughput | Δ | READ p50 / p95 / p99, M2 → M3 | UPDATE p50 / p95 / p99, M2 → M3 | M3 errors |
|---|---|---|---|---|---|---|
| load, 8 thr | 374 | 328 | −12 % | — | INSERT 19.0 / 37.0 / 54.5 → 22.0 / 37.6 / 57.2 | 0 |
| A t1 | 250 | 138 | −45 % | 3.7 / 4.6 / 8.1 → 5.4 / 6.3 / 10.3 | 3.9 / 4.8 / 8.2 → 8.6 / 9.8 / 13.8 | 0 |
| A t8 | 384 | 256 | −33 % | 17.6 / 37.6 / 55.8 → 29.8 / 47.0 / 67.7 | 19.2 / 39.7 / 58.4 → 26.5 / 48.0 / 70.8 | 0 |
| A t32 | 293 | not measured | — | 82.2 / 259.6 / 392.4 → — | 86.8 / 264.4 / 397.1 → — | timeout, §6 |
| C t1 | 268 | not run | — | 3.6 / 4.3 / 7.2 → — | — | — |
| C t8 | 394 | 230 | −42 % | 17.8 / 38.4 / 58.3 → 32.0 / 45.5 / 70.2 | — | 0 |
| C t32 | 315 | not run | — | 79.9 / 238.5 / 355.8 → — | — | — |

- p99, M2 → M3: A t1 READ +27 %, UPDATE +68 %. A t8 READ +21 %, UPDATE +21 %. C t8 READ +20 %.
- M3 RunTime: load 305 s, A t1 1450 s, A t8 780 s, C t8 868 s. Evidence: `w2r2/` (load, A), `w2r2-c/` (C t8).

## 2. W comparison (A, 8 threads, N=3)

Same data, no reload. Only the coordinator container is restarted with new `KV_W`/`KV_R` (spec R10).

| W / R | Throughput | READ p50 / p95 / p99 | UPDATE p50 / p95 / p99 | Errors | RunTime, s |
|---|---|---|---|---|---|
| 1 / 3 | 201 | 41.1 / 71.7 / 99.5 | 30.3 / 60.2 / 87.3 | 0 | 994 |
| **2 / 2** | 256 | 29.8 / 47.0 / 67.7 | 26.5 / 48.0 / 70.8 | 0 | 780 |
| 3 / 1 | 358 | 20.1 / 25.8 / 46.1 | 21.7 / 34.8 / 56.6 | 0 | 559 |
| M2 (no replicas) | 384 | 17.6 / 37.6 / 55.8 | 19.2 / 39.7 / 58.4 | 0 | 521 |

- Evidence: `w1r3/`, `w2r2/`, `w3r1/`. `conditions.txt` in each folder holds the coordinator `/health` with the active `w`/`r`.

## 3. Conditions

Identical to M2 ([../m2/benchmark.md](../m2/benchmark.md) §2) except:

| Parameter | M2 | M3 | Source |
|---|---|---|---|
| kv-app image | `8e35301…` | `e1c1ad8…` | `conditions.txt` |
| Shards | 2 × t3.micro | 2 shards × 3 replicas = 6 × t3.micro, across two AZs | `conditions.txt`, `infra/app.yaml` |
| Quorum | — | N=3; W/R per table | `conditions.txt` (`coordinator_health`) |
| Load | once | once, at W2/R2; the W runs reuse the data (`SKIP_LOAD=1`) | `scripts/m3/bench.sh` |

- Reproduce: `scripts/m3/bench.sh <Owner>` against a deployed `kv-app`.

## 4. Data spread

Items per replica (`/health.items`), right after the load (`w2r2/shards.txt`):

| Shard | r1 | r2 | r3 | Share |
|---|---|---|---|---|
| shard-1 | 49 897 | 49 897 | 49 897 | 49.90 % |
| shard-2 | 50 103 | 50 103 | 50 103 | 50.10 % |

- Every replica of a shard holds the same item count and the same `last_offset`. Shard split matches M2 to the item (49 897 / 50 103).

Reads served per replica (`/health.reads`), cumulative over the W2/R2 A t1, A t8 and partial A t32 runs (`w1r3/shards.txt`, captured before the W1/R3 run):

| Shard | r1 | r2 | r3 |
|---|---|---|---|
| shard-1 | 85 626 (33.5 %) | 84 770 (33.2 %) | 84 835 (33.2 %) |
| shard-2 | 76 928 (33.6 %) | 75 823 (33.1 %) | 76 016 (33.2 %) |

- R5 target: 33 % ± 5 % per replica. Measured: 33.1–33.6 %. Met.

## 5. What the numbers say (control question 8: how p99 changed)

- **Single client (A t1): replication adds a fixed cost, writes pay more.** UPDATE p50 +4.7 ms (3.9 → 8.6), p99 +5.6 ms. READ p50 +1.7 ms, p99 +2.2 ms. Likely cause (hypothesis, no per-hop timing): a write now has an extra hop, leader → follower, and returns only after the slower of the needed acks (W=2: leader + 1 follower). A read fans out to R=2 replicas in parallel and waits for the slower of the two.
- **Under load (A t8): both p99s +21 %, throughput −33 %.** At t8 the coordinator was CPU-bound (CloudWatch ~54 % on 2 vCPU = one core busy, single uvicorn process). Hypothesis: queueing at the coordinator dominates the p99, and each read now costs it two upstream calls instead of one.
- **The W table points to coordinator work, not ack waits, as the t8 driver.** W3/R1 waits for all 3 acks on every write. It was still the fastest M3 setting: 358 ops/s, UPDATE p99 56.6 ms, READ p99 46.1 ms. W1/R3 waits for the fewest acks and was the slowest: 201 ops/s, UPDATE p99 87.3 ms. What differs is R: the coordinator makes R upstream calls per read but one per write, because the leader fans the write out. Hypothesis: more coordinator calls per op means more coordinator CPU per op, so every operation queues longer. Not separated by measurement: no per-hop or per-process CPU breakdown.
- **C t8 agrees.** In M2, read-only C beat A at t8 (394 vs 384 ops/s). In M3 at W2/R2 it is slower (230 vs 256), because every C op is a 2-call read.
- **W3/R1 READ p99 (46.1 ms) beat M2 (55.8 ms).** Both make one upstream call per read. One run each, so run-to-run noise is not measured: treat it as "about equal", not "better".
- **Ack cost is visible only without queueing.** At t1, UPDATE p50 is 8.6 ms against READ 5.4 ms. Under t8 queueing the difference disappears.
- **The extra cost is a price for durability and availability.** One replica can die without stopping W2/R2 (R5, R6).

## 6. Failed runs and known issues

### A t32: conntrack table full on the coordinator host (this run)

- What failed: A t32 at W2/R2 did not finish within `RUN_TIMEOUT_S=1800`. YCSB wrote no summary, so there are no latencies or error counts for this run.
- Measured (`w2r2/m2-a-t32-timeout.txt`):
  - The coordinator kernel logged `nf_conntrack: table full, dropping packet` every minute from 20:55 (t32 start) to 21:25. That is 3 480 messages, after rate limiting suppressed ~400 more every 5 s. None appeared during the load, A t1 or A t8.
  - `nf_conntrack_max = 7680` on the t3.micro.
  - Requests served by each replica fell from ~6 800/min (A t8) to ~1 200/min (A t32), with no replica errors.
  - Coordinator CPU fell from ~54 % (A t8) to ~22 % (A t32): the coordinator was waiting, not computing.
  - Side effect: SSH to the coordinator failed during t32. The Instance Connect key lookup (`eic_run_authorized_keys … status 28`, curl timeout to IMDS) hit the same dropped packets.
- Cause hypothesis, not verified: `httpx.AsyncClient` defaults keep at most 20 idle connections per pool. At 32 threads with R=2, the coordinator has up to ~64 upstream calls in flight. Connections above 20 are opened and closed per request, and each closed connection holds a conntrack entry in TIME_WAIT. M2 at t32 made one upstream call per request, which is below the level where this broke.
- Lost evidence: `scripts/m3/bench.sh`'s EXIT trap restores W2/R2 by restarting the coordinator container, which cleared its log before it could be collected.
- Fix options for the controller: set httpx `Limits` (keep-alive ≥ concurrency), raise `nf_conntrack_max` in the AMI user data, or skip conntrack for coordinator ↔ replica traffic. Then rerun A t32, C t1, C t32.

### Lag measurement bug (first attempt, fixed in `e1c1ad8`)

- First attempt: [evidence/bench/20261210T183838Z/](evidence/bench/20261210T183838Z/), image `99445cc`. Under A t8: `[READ], Return=ERROR, 72`. In the first minute of A t32: 49 GET and 47 PUT 503s. The bench was stopped. The replicas logged no 5xx.
- Root cause: the coordinator computed `lag = ref.last_offset − replica.last_offset` from each replica's own heartbeat, and each replica takes that snapshot at a different instant, every 2 s. At ~58 writes/s per shard, healthy replicas differed by more than `KV_MAX_LAG` (100), and `/shards` even showed the leader lagging. `read_set` dropped them, fewer than R remained, and reads returned `503 read_quorum_not_reached`.
- Fix:
  - `96efe05`: the leader reports each follower's acked offset in its heartbeat. Lag is measured from that one snapshot. Lag alone no longer shrinks the read set below R.
  - `13154f6`: one WARNING line with the reason for every 5xx.
  - `e1c1ad8`: ignore a stale-high ack after a follower restart.
- Verified by this run: 0 READ errors at A t8 (was 72), and no coordinator 5xx in W1/R3, W3/R1 or C t8.

### ≤ 6 s window: reads to a just-died replica can return 503

- A replica is marked dead only after `KV_DEAD_AFTER_S` = 6 s without a heartbeat (3 missed 2 s beats).
- Inside that window, the round-robin can still put the dead replica into a read set. If fewer than R replicas answer, the read returns `503 read_quorum_not_reached`.
- There is no fallback to the third replica, by design (R5: answered < R → 503). The client must retry. Not exercised in this bench: no replica died during the runs.

## 7. For M4 / M5

- Rerun A t32, C t1 and C t32 once the conntrack limit is addressed, so the headline set is complete.
- Collect coordinator logs before anything restarts the coordinator container.
- M4 should add per-host CPU and conntrack metrics, so the coordinator and the client can be separated as bottlenecks.
