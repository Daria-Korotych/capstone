# M3 benchmark: replication (N=3) vs the M2 baseline

Conditions as in [M2](../m2/benchmark.md) §2, except 6 replica instances (2 shards × 3, two AZs) and the quorum. 200 000 ops per run, 100 000 inserts per load. Latency in ms, throughput in ops/s. One run per cell, so differences under ~15 % throughput or ~50 % p99 are noise-level.

| Session (2026-12-10 UTC) | Image | Evidence |
|---|---|---|
| 1 | `e1c1ad8` | [20261210T200652Z](evidence/bench/20261210T200652Z/) |
| 2 | `2c1a146` (connection fix) | [20261210T230838Z](evidence/bench/20261210T230838Z/) |

## 1. M2 vs M3, W2/R2

| Run | Image | Throughput M2 → M3 | READ p50 / p95 / p99, M2 → M3 | UPDATE p50 / p95 / p99, M2 → M3 | Errors |
|---|---|---|---|---|---|
| load t8 | 2c1a146 | 374 → 294 (−21 %) | — | INSERT 19.0 / 37.0 / 54.5 → 24.1 / 44.4 / 71.9 | 0 |
| A t1 | e1c1ad8 | 250 → 138 (−45 %) | 3.7 / 4.6 / 8.1 → 5.4 / 6.3 / 10.3 | 3.9 / 4.8 / 8.2 → 8.6 / 9.8 / 13.8 | 0 |
| A t8 | e1c1ad8 | 384 → 256 (−33 %) | 17.6 / 37.6 / 55.8 → 29.8 / 47.0 / 67.7 | 19.2 / 39.7 / 58.4 → 26.5 / 48.0 / 70.8 | 0 |
| A t8 | 2c1a146 | 384 → 220 (−43 %) | 17.6 / 37.6 / 55.8 → 33.8 / 61.7 / 99.6 | 19.2 / 39.7 / 58.4 → 30.2 / 61.2 / 99.6 | 0 |
| A t32 | 2c1a146 | 293 → 165 (−44 %) | 82 / 260 / 392 → 145 / 432 / 685 | 87 / 264 / 397 → 157 / 464 / 727 | 1 READ |
| C t1 | 2c1a146 | 268 → 153 (−43 %) | 3.6 / 4.3 / 7.2 → 5.8 / 10.1 / 18.1 | — | 0 |
| C t8 | e1c1ad8 | 394 → 230 (−42 %) | 17.8 / 38.4 / 58.3 → 32.0 / 45.5 / 70.2 | — | 0 |
| C t32 | 2c1a146 | 315 → 125 (−60 %) | 80 / 239 / 356 → 221 / 493 / 780 | — | 1 READ |

## 2. Quorum: A t8, session 1

| W / R | Throughput | READ p99 | UPDATE p99 | Errors |
|---|---|---|---|---|
| 1 / 3 | 201 | 99.5 | 87.3 | 0 |
| **2 / 2** | 256 | 67.7 | 70.8 | 0 |
| 3 / 1 | 358 | 46.1 | 56.6 | 0 |
| M2 | 384 | 55.8 | 58.4 | 0 |

## 3. Data and read spread

| Shard | Items per replica (r1 = r2 = r3) | Share | Reads r1 / r2 / r3 |
|---|---|---|---|
| shard-1 | 49 897 | 49.9 % | 33.5 / 33.2 / 33.2 % |
| shard-2 | 50 103 | 50.1 % | 33.6 / 33.1 / 33.2 % |

Replicas identical; R5 target 33 ± 5 % met.

## 4. What the numbers say (control question 8)

- **p99 rises in every run, more under load:** +2–11 ms at t1, +20–78 % at t8, +75–119 % at t32. Throughput −33…−60 %.
- **t1, no queueing: writes pay the extra hop.** UPDATE p50 +4.7 ms (coordinator → leader → follower, wait for W=2), READ p50 +1.7 ms (2 parallel reads, wait for the slower).
- **t8 / t32: the coordinator is the bottleneck.** One uvicorn process at ~100 % of one core in every loaded run; each read now costs it 2 upstream calls instead of 1.
- **Calls per op, not ack waits, drive t8** *(hypothesis)*: W3/R1 waits for all 3 acks yet is fastest (1 call per read); W1/R3 waits for the fewest acks and is slowest (3 calls per read).
- **C (100 % reads) is now slower than A** at t8 and t32, for the same reason. In M2 it was faster.
- **Session noise:** the same A t8 ran −14 % / p99 +45 % slower in session 2; cause not separated (pool size or instance placement).
- **What it buys:** one replica can die without stopping W2/R2 reads or writes.

## 5. Bugs found by the benchmark

| # | Symptom | Root cause | Fix | Status |
|---|---|---|---|---|
| 1 | A t8: 72 READ 503 | lag compared from heartbeats taken at different instants → healthy replicas looked > 100 behind | lag from the leader's acks (`96efe05`, `e1c1ad8`) | fixed, 0 errors since |
| 2 | A t32: hang, then 16 803 × 503 `ConnectTimeout` | httpx keep-alive pool of 20 → connections reopened → conntrack table (7 680) full → SYNs dropped | pool 128 + conntrack 131 072 (`2892470`, `e24cfd9`, `2c1a146`) | fixed: 0 drops, conntrack peak 213 (was 33 645) |
| 3 | 2 READ 503 in ~1 M ops, `ReadError` at t32 start | *hypothesis:* client keeps idle connections 60 s, uvicorn closes them after 5 s | client expiry < 5 s, or read fallback (M4 R9) | open |
| 4 | ≤ 6 s after a replica dies, some R=2 reads 503 | dead replica still in the read set until missed heartbeats; no fallback | read fallback (M4 R9) | open, by design in M3 |

## 6. Next

- A t8 with `KV_HTTP_POOL_SIZE=20` on the same instances, to separate pool cost from session noise.
- Coordinator: more uvicorn workers or a larger instance (M5).
- M4: per-host CPU and conntrack metrics.
