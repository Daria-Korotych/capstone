# M3 benchmark: replication (N=3) against the M2 baseline

Two sessions on 2026-12-10 (UTC), W2/R2 unless stated:

| Session | Image | Runs | Raw output |
|---|---|---|---|
| 1 | `e1c1ad863714e646f505e5988caafbe0b99c19ff` | load, A t1, A t8, C t8; A t8 at W1/R3 and W3/R1; A t32 failed (§6.1) | [evidence/bench/20261210T200652Z/](evidence/bench/20261210T200652Z/) |
| 2 | `2c1a146c88005c616c6195a7e01964e1a21136a3` (connection fix, §6.1) | fresh deploy, load, A t32, A t8, C t1, C t32 | [evidence/bench/20261210T230838Z/](evidence/bench/20261210T230838Z/) |

- **Complete:** every M2 headline run now has an M3 number. A t8 and the load ran in both sessions.
- **Errors:** 2 failed operations in session 2's 900 000: one READ each in A t32 and C t32, both `503 read_quorum_not_reached` with cause `ReadError` (§6.2). Every other run: `Return=OK` = `Operations`, no `Return=ERROR`.
- **Conntrack:** 0 "table full" drops on the coordinator and both leaders in session 2 (§6.1). Peak `nf_conntrack_count` 213 on the coordinator; session 1 hit the 7 680 limit.

## 1. Result: M2 vs M3 at W2/R2

Latency in ms. Throughput in ops/s. 200 000 operations per run (load: 100 000 inserts). Δ = M3 vs M2 throughput.

| Run | M3 image | M2 throughput | M3 throughput | Δ | READ p50 / p95 / p99, M2 → M3 | UPDATE p50 / p95 / p99, M2 → M3 | M3 errors |
|---|---|---|---|---|---|---|---|
| load, 8 thr | e1c1ad8 | 374 | 328 | −12 % | — | INSERT 19.0 / 37.0 / 54.5 → 22.0 / 37.6 / 57.2 | 0 |
| load, 8 thr | 2c1a146 | 374 | 294 | −21 % | — | INSERT 19.0 / 37.0 / 54.5 → 24.1 / 44.4 / 71.9 | 0 |
| A t1 | e1c1ad8 | 250 | 138 | −45 % | 3.7 / 4.6 / 8.1 → 5.4 / 6.3 / 10.3 | 3.9 / 4.8 / 8.2 → 8.6 / 9.8 / 13.8 | 0 |
| A t8 | e1c1ad8 | 384 | 256 | −33 % | 17.6 / 37.6 / 55.8 → 29.8 / 47.0 / 67.7 | 19.2 / 39.7 / 58.4 → 26.5 / 48.0 / 70.8 | 0 |
| A t8 | 2c1a146 | 384 | 220 | −43 % | 17.6 / 37.6 / 55.8 → 33.8 / 61.7 / 99.6 | 19.2 / 39.7 / 58.4 → 30.2 / 61.2 / 99.6 | 0 |
| A t32 | 2c1a146 | 293 | 165 | −44 % | 82.2 / 259.6 / 392.4 → 145.2 / 431.6 / 685.1 | 86.8 / 264.4 / 397.1 → 156.8 / 463.6 / 726.5 | 1 READ |
| C t1 | 2c1a146 | 268 | 153 | −43 % | 3.6 / 4.3 / 7.2 → 5.8 / 10.1 / 18.1 | — | 0 |
| C t8 | e1c1ad8 | 394 | 230 | −42 % | 17.8 / 38.4 / 58.3 → 32.0 / 45.5 / 70.2 | — | 0 |
| C t32 | 2c1a146 | 315 | 125 | −60 % | 79.9 / 238.5 / 355.8 → 220.9 / 493.3 / 779.8 | — | 1 READ |

- p99, M2 → M3: A t1 READ +27 %, UPDATE +68 %. A t8 READ +21 % / +78 % (e1c1ad8 / 2c1a146), UPDATE +21 % / +71 %. A t32 READ +75 %, UPDATE +83 %. C t1 READ +152 %. C t8 READ +20 %. C t32 READ +119 %.
- M3 RunTime, s: load 305 / 340, A t1 1450, A t8 780 / 908, A t32 1214, C t1 1308, C t8 868, C t32 1602.
- Evidence: session 1 `w2r2/` (load, A), `w2r2-c/` (C t8). Session 2 `w2r2/` (all; `conditions-a.txt` / `shards-a.txt` for the A call, `conditions.txt` / `shards.txt` for the C call).

### A t8 and load: same workload, two images

The pool change (§6.1) should not matter where there was no churn: at 8 threads the coordinator needs at most ~16 upstream connections, under httpx's old default of 20. One run each, different instances, so run-to-run noise is not measured.

| Run | Metric | e1c1ad8 | 2c1a146 | Δ |
|---|---|---|---|---|
| A t8 | throughput | 256.5 | 220.3 | −14 % |
| A t8 | READ p50 / p95 / p99 | 29.8 / 47.0 / 67.7 | 33.8 / 61.7 / 99.6 | +13 % / +31 % / +47 % |
| A t8 | UPDATE p50 / p95 / p99 | 26.5 / 48.0 / 70.8 | 30.2 / 61.2 / 99.6 | +14 % / +27 % / +41 % |
| load | throughput | 328.0 | 293.8 | −10 % |
| load | INSERT p50 / p95 / p99 | 22.0 / 37.6 / 57.2 | 24.1 / 44.4 / 71.9 | +10 % / +18 % / +26 % |

- Both no-churn runs got slower on the new image, the tails most. So the result did move, in the wrong direction.
- Coordinator CPU was the same, ~55 % of 2 vCPU (one uvicorn core saturated) in both sessions; t3 credit mode `unlimited`, so no throttling (`coordinator-cpu-call-a.txt`). Same CPU, fewer ops → more coordinator CPU per op.
- Hypothesis 1, not verified: a larger httpx/httpcore pool costs more CPU per request. httpcore scans its connection list on every request, and after A t32 the pool held many more idle connections.
- Hypothesis 2, not verified: order and placement. Session 2 ran A t8 right after A t32, on freshly launched instances; session 1 ran it after A t1.
- Telling them apart needs an A t8 rerun with `KV_HTTP_POOL_SIZE=20` on the same instances. Not run in this session.

## 2. W comparison (A, 8 threads, N=3)

Session 1, image `e1c1ad8`. Same data, no reload. Only the coordinator container is restarted with new `KV_W`/`KV_R` (spec R10).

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
| kv-app image | `8e35301…` | session 1 `e1c1ad8…`, session 2 `2c1a146…` | `conditions.txt` |
| Shards | 2 × t3.micro | 2 shards × 3 replicas = 6 × t3.micro, across two AZs | `conditions.txt`, `infra/app.yaml` |
| Quorum | — | N=3; W/R per table | `conditions.txt` (`coordinator_health`) |
| Load | once | once per session, at W2/R2; later runs reuse the data (`SKIP_LOAD=1`) | `scripts/m3/bench.sh`, `run-bench.sh` |
| Conntrack | t3.micro default `nf_conntrack_max` 7 680 | session 2: 131 072, TIME_WAIT timeout 30 s, on every host | `conntrack.txt` |
| Run order | A t1, t8, t32, then C | session 2: load, A t32, A t8, then C t1, C t32 | `run-bench.sh` calls |

- Reproduce: `scripts/m3/bench.sh <Owner>` against a deployed `kv-app`. Session 2 used `run-bench.sh` directly, two calls (A with load, then C with `SKIP_LOAD=1`), since the W runs were not repeated.

## 4. Data spread

Items per replica (`/health.items`), right after the load (session 1 `w2r2/shards.txt`; session 2 `w2r2/shards-a.txt` gives the same counts):

| Shard | r1 | r2 | r3 | Share |
|---|---|---|---|---|
| shard-1 | 49 897 | 49 897 | 49 897 | 49.90 % |
| shard-2 | 50 103 | 50 103 | 50 103 | 50.10 % |

- Every replica of a shard holds the same item count and the same `last_offset`. Shard split matches M2 to the item (49 897 / 50 103).

Reads served per replica (`/health.reads`), cumulative over the session 1 W2/R2 A t1, A t8 and partial A t32 runs (`w1r3/shards.txt`, captured before the W1/R3 run):

| Shard | r1 | r2 | r3 |
|---|---|---|---|
| shard-1 | 85 626 (33.5 %) | 84 770 (33.2 %) | 84 835 (33.2 %) |
| shard-2 | 76 928 (33.6 %) | 75 823 (33.1 %) | 76 016 (33.2 %) |

- R5 target: 33 % ± 5 % per replica. Measured: 33.1–33.6 %. Met.

## 5. What the numbers say (control question 8: how p99 changed)

READ / UPDATE p99 in ms, M2 → M3 at W2/R2:

| Threads | A READ | A UPDATE | C READ |
|---|---|---|---|
| 1 | 8.1 → 10.3 (+27 %) | 8.2 → 13.8 (+68 %) | 7.2 → 18.1 (+152 %) |
| 8 | 55.8 → 67.7 / 99.6 (+21 % / +78 %) | 58.4 → 70.8 / 99.6 (+21 % / +71 %) | 58.3 → 70.2 (+20 %) |
| 32 | 392.4 → 685.1 (+75 %) | 397.1 → 726.5 (+83 %) | 355.8 → 779.8 (+119 %) |

(t8 A: session 1 / session 2.)

- **p99 rises with every M3 run, and the gap widens with load.** About +2–11 ms at t1, +20 % (session 1) at t8, +75–119 % at t32. Throughput falls 43–45 % at t1 and 44–60 % at t32.
- **Single client (t1): replication adds a fixed cost, writes pay more.** A UPDATE p50 +4.7 ms (3.9 → 8.6), p99 +5.6 ms. A READ p50 +1.7 ms, p99 +2.2 ms. Hypothesis (no per-hop timing): a write has an extra hop, leader → follower, and returns after the slower of the needed acks (W=2: leader + 1 follower). A read fans out to R=2 replicas in parallel and waits for the slower one.
- **Under load (t8, t32): the coordinator is the bottleneck.** At t8 and t32 it ran one core flat out in both sessions (~55 % of 2 vCPU, single uvicorn process; `top` during A t32: uvicorn 94 %). Each read costs it R=2 upstream calls instead of M2's one. Hypothesis: queueing at the coordinator dominates p99; at t32 32 clients queue behind one core, so p99 grows faster than at t8.
- **The W table points to coordinator work, not ack waits, as the t8 driver.** W3/R1 waits for all 3 acks on every write and was still the fastest M3 setting: 358 ops/s, UPDATE p99 56.6 ms, READ p99 46.1 ms. W1/R3 waits for the fewest acks and was the slowest: 201 ops/s, UPDATE p99 87.3 ms. What differs is R: R upstream calls per read, one per write. Hypothesis: more coordinator calls per op, more CPU per op, longer queues. Not separated by measurement.
- **C agrees.** In M2, read-only C beat A at every thread count. In M3, C t8 (230) is slower than A t8 (256, same session), likely because every C op is a 2-call read. Same at t32: C 125 vs A 165 ops/s, C READ p99 779.8 vs 685.1 ms (same session). At t1, C (153) beat A (138, session 1, other image). Hypothesis: without queueing, two parallel reads cost about one round trip, and a write's leader → follower chain costs more.
- **W3/R1 READ p99 (46.1 ms) beat M2 (55.8 ms).** Both make one upstream call per read. One run each, so noise is not measured: treat it as "about equal".
- **Ack cost is visible only without queueing.** At t1, UPDATE p50 is 8.6 ms against READ 5.4 ms. Under t8 and t32 queueing the difference disappears (t32: 156.8 vs 145.2 ms).
- **The extra cost buys durability and availability.** One replica can die without stopping W2/R2 (R5, R6).
- **Noise caveat.** A t8 differs by 14 % in throughput and 41–47 % in p99 between the two sessions (§1). C t1 READ p95 / p99 (10.1 / 18.1 ms, session 2) is also well above session 1's A t1 READ (6.3 / 10.3 ms). Every M3 number here is one run, so differences under ~15 % in throughput or ~50 % in p99 are not established.

## 6. Bugs found by this benchmark and known issues

### 6.1 Second bug: connection churn exhausted conntrack (fixed in 2c1a146)

- **Symptoms.**
  - Session 1, A t32: no progress, killed at `RUN_TIMEOUT_S=1800`, no YCSB summary. Replica request rate fell from ~6 800/min (t8) to ~1 200/min; coordinator CPU fell from ~54 % to ~22 %, so it was waiting, not computing. SSH to the coordinator failed (Instance Connect key lookup to IMDS timed out).
  - Hypothesis test, `nf_conntrack_max` raised to 131 072 by hand on the coordinator only: no stall, but 16 803 × 503 (`leader_unavailable`, `read_quorum_not_reached`, cause `ConnectTimeout`).
- **Evidence.**
  - Session 1 (`20261210T200652Z/w2r2/m2-a-t32-timeout.txt`): coordinator kernel `nf_conntrack: table full, dropping packet` every minute 20:55–21:25, 3 480 logged plus rate-limited. `nf_conntrack_max` = 7 680. None during load, t1, t8.
  - Hypothesis test (`20261210T222318Z-conntrack-test/`): coordinator `nf_conntrack_count` peaked at 33 645. Then the leaders filled: shard-1-r1 884 and shard-2-r1 740 "table full" messages; followers 0.
- **Root cause.** Coordinator and replicas used `httpx.AsyncClient` with default `Limits`: at most 20 keep-alive connections. At 32 clients with R=2 fan-out, plus leader pushes, more than 20 connections are in flight; the extras were closed after each request and reopened. Each closed TCP connection holds a conntrack entry for 120 s (TIME_WAIT), so thousands of new connections per second filled a 7 680-entry table and the kernel dropped SYNs. M2 made one upstream call per request and stayed under the limit.
- **Fix.**
  - `2892470` fix(kv): one client factory for coordinator and replicas, `KV_HTTP_POOL_SIZE` (default 128) for both `max_connections` and `max_keepalive_connections`, keep-alive expiry 60 s. Local churn check (64 clients, 20 s): coordinator → replica TIME_WAIT 68 → 0.
  - `e24cfd9` fix(infra): UserData on every host sets `nf_conntrack_max = 131072` and `nf_conntrack_tcp_timeout_time_wait = 30` before the container starts (defense in depth).
  - `2c1a146` fix(kv): behavioural keep-alive test (counts connections accepted by a real server) and safer sysctl apply.
- **Verification (session 2, `20261210T230838Z/w2r2/conntrack.txt`, `conntrack-samples.txt`).**
  - After deploy: `nf_conntrack_max` = 131 072 and TIME_WAIT timeout 30 s on the coordinator, shard-1-r1, shard-2-r1.
  - A t32 finished in 1 214 s with 1 error (was: timeout, or 16 803 errors). C t32 finished in 1 602 s with 1 error. Both errors are §6.2, not connect timeouts.
  - "table full" count 0 on all three hosts after every call. `nf_conntrack_count` sampled every ~2 min: coordinator peak 213, leaders peak 67 (was 33 645 on the coordinator). Inference: the peak is far below the old 7 680 limit too, so the pool fix alone would likely have been enough; the sysctl is margin.

### 6.2 Two READ 503s at the start of t32 runs: stale keep-alive connection (not fixed)

- Coordinator log (`coordinator-after-call-c-non2xx.txt`), the only two 5xx in session 2:
  - 23:18:03, ~20 s into A t32, right after the load: `GET … -> 503 {'error': 'read_quorum_not_reached', 'shard': 'shard-1'} cause=r2: ReadError`.
  - 00:21:34, seconds into C t32, right after C t1: same error, `cause=r1: ReadError`.
- Both came at a step up in concurrency after a quieter phase, never in steady state.
- Hypothesis, not verified: the coordinator now keeps idle connections for 60 s (`KEEPALIVE_EXPIRY_S`), but uvicorn on the replicas closes idle connections after its default `--timeout-keep-alive` of 5 s. During the load only leaders get coordinator traffic, and C t1 keeps only ~2 connections busy, so most pooled connections sat idle. When t32 opened the throttle, a read reused one the server had just closed and got `ReadError`. With R=2 and no retry, one failed replica means 503.
- Fix options for the controller: client keep-alive expiry below the server's (e.g. 4 s), a higher uvicorn `--timeout-keep-alive`, or one retry on `ReadError`/`RemoteProtocolError` for idempotent calls.

### 6.3 Lag measurement bug (first attempt, fixed in `e1c1ad8`)

- First attempt: [evidence/bench/20261210T183838Z/](evidence/bench/20261210T183838Z/), image `99445cc`. Under A t8: `[READ], Return=ERROR, 72`. In the first minute of A t32: 49 GET and 47 PUT 503s. The bench was stopped. The replicas logged no 5xx.
- Root cause: the coordinator computed `lag = ref.last_offset − replica.last_offset` from each replica's own heartbeat, and each replica takes that snapshot at a different instant, every 2 s. At ~58 writes/s per shard, healthy replicas differed by more than `KV_MAX_LAG` (100), and `/shards` even showed the leader lagging. `read_set` dropped them, fewer than R remained, and reads returned `503 read_quorum_not_reached`.
- Fix:
  - `96efe05`: the leader reports each follower's acked offset in its heartbeat. Lag is measured from that one snapshot. Lag alone no longer shrinks the read set below R.
  - `13154f6`: one WARNING line with the reason for every 5xx.
  - `e1c1ad8`: ignore a stale-high ack after a follower restart.
- Verified by session 1: 0 READ errors at A t8 (was 72), and no coordinator 5xx in W1/R3, W3/R1 or C t8.

### 6.4 ≤ 6 s window: reads to a just-died replica can return 503

- A replica is marked dead only after `KV_DEAD_AFTER_S` = 6 s without a heartbeat (3 missed 2 s beats).
- Inside that window, the round-robin can still put the dead replica into a read set. If fewer than R replicas answer, the read returns `503 read_quorum_not_reached`.
- There is no fallback to the third replica, by design (R5: answered < R → 503). The client must retry. Not exercised in this bench: no replica died during the runs.

## 7. For M4 / M5

- The coordinator is the M3 bottleneck: one uvicorn process on one core. More workers or a bigger coordinator should move every t8/t32 number.
- Settle the A t8 slowdown on `2c1a146`: rerun with `KV_HTTP_POOL_SIZE=20` on the same instances.
- Close the stale keep-alive race (§6.2).
- M4 should add per-host CPU and conntrack metrics, so the coordinator and the client can be separated as bottlenecks.
