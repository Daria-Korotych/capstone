# M2 benchmark baseline

Run 2026-12-01 (UTC, conditions recorded 14:59:14Z). **0 errors in all runs**: every `Return=OK` count equals its `Operations` count, no `Return=ERROR` line. Raw output: [evidence/bench/20261201T145107Z/](evidence/bench/20261201T145107Z/).

## 1. Result

Latency in ms (YCSB reports µs). Throughput in ops/s.

| Workload | Threads | Throughput | READ p50 / p95 / p99 | UPDATE p50 / p95 / p99 | Errors | RunTime, s |
|---|---|---|---|---|---|---|
| A | 1 | 250 | 3.7 / 4.6 / 8.1 | 3.9 / 4.8 / 8.2 | 0 | 800 |
| A | 8 | 384 | 17.6 / 37.6 / 55.8 | 19.2 / 39.7 / 58.4 | 0 | 521 |
| A | 32 | 293 | 82.2 / 259.6 / 392.4 | 86.8 / 264.4 / 397.1 | 0 | 683 |
| C | 1 | 268 | 3.6 / 4.3 / 7.2 | — | 0 | 747 |
| C | 8 | 394 | 17.8 / 38.4 / 58.3 | — | 0 | 508 |
| C | 32 | 315 | 79.9 / 238.5 / 355.8 | — | 0 | 635 |

- Each run: 200 000 operations. A splits them READ / UPDATE, e.g. t1: 99 789 / 100 211.
- Load phase (`load-m2-a.txt`): 100 000 inserts, 8 threads, 374 ops/s, INSERT p50 / p95 / p99 = 19.0 / 37.0 / 54.5 ms, 0 errors.

## 2. Conditions

| Parameter | Value | Source |
|---|---|---|
| kv-app image | `8e35301b41e4bd764faad565f3851e47f9e828c5` | `conditions.txt` |
| Coordinator | 1 × t3.micro, single uvicorn process | `conditions.txt`, `Dockerfile` |
| Shards | 2 × t3.micro, in-memory | `conditions.txt` |
| Bench client | 1 × t3.small | `conditions.txt` |
| Ring | 200 vnodes per shard | `conditions.txt`, ADR-0006 |
| Records / operations | 100 000 / 200 000 per run | `conditions.txt` |
| Item size | 10 fields × 100 bytes | `bench/workloads/m2-a`, `m2-c` |
| Threads | 1, 8, 32 (load: 8) | `conditions.txt`, `run-bench.sh` |
| Network | us-east-1a, all hosts in the same AZ, client → coordinator over private IPs | `architecture.md`, `infra/bench.yaml` |
| Client | YCSB 0.17.0, own binding `kv.ycsb.KvClient`, Eclipse Temurin 17 JRE | `bench/Dockerfile` |

- JRE: the brief named Corretto; any JRE 17 is equivalent for a load client.
- Reproduce: `scripts/run-bench.sh <Owner>` against a deployed `kv-app` stack. It builds the image, creates and deletes the `kv-bench` stack, writes a new evidence folder.

## 3. Data spread

From `shards.txt`, right after the load:

| Shard | Items | Share |
|---|---|---|
| shard-1 | 49 897 | 49.90 % |
| shard-2 | 50 103 | 50.10 % |
| Total | 100 000 | |

- ADR-0006 target: largest shard ≤ 55 %. Measured: 50.10 %. Met.
- ADR spike predicted 50.08 / 49.92 for `user<N>` keys; real YCSB keys are hashed (`user` + hash), so a different 0.1 pp skew is expected.

## 4. Workload choice (control question 8)

| Workload | Read / write | Chosen | Why |
|---|---|---|---|
| A | 50 % read / 50 % update, zipfian | Yes, headline | Point reads and writes both go through the router; zipfian makes hot keys; most sensitive to write cost, which M3 replication changes |
| C | 100 % read, zipfian | Yes, bound | Read-only path: the no-write bound next to A |
| B | 95 % read / 5 % update | No | Lies between A and C, adds nothing |
| E | 95 % scan / 5 % insert | No | Scan is not implemented (`KvClient.scan` returns `NOT_IMPLEMENTED`) |

- A–F are the standard YCSB core workloads. Only sizes changed (`recordcount`, `operationcount`); proportions and distribution are stock.

## 5. What the numbers say

- **Throughput peaks at 8 threads among the measured points** (1, 8, 32 measured; the true peak lies between 2 and 31). 1 → 8: throughput +53 % (A, 250 → 384) / +47 % (C, 268 → 394), p50 ×4.8–5.0. 8 → 32: throughput **drops** (A −24 %, C −20 %), p99 ~0.4 s (A UPDATE 397 ms). Likely: extra clients only queue.
- **READ ≈ UPDATE.** A t1 p50: 3.7 vs 3.9 ms. Likely because both are one in-memory dict operation behind two HTTP hops (client → coordinator → shard). C vs A throughput: t1 +7 %, t8 +2.7 %, t32 +7.5 %; one run each, so run-to-run noise is not measured.
- **Bottleneck: two suspects, not separated.** (1) Coordinator: single uvicorn process, Python, t3.micro (2 vCPU), every request passes it. (2) The t3.small YCSB client at 32 threads. No CPU metrics yet (M4) to tell them apart.

## 6. Known limits

- Update is a full PUT replace (see the `KvClient` class comment); no retries.
- Data in memory; one coordinator; 2 shards only.
- One t3.small client: that it is not the limit is an assumption.

## 7. For M3 / M5

Keep identical: workloads `m2-a`, `m2-c` unchanged; threads 1, 8, 32 (load 8); t3.micro coordinator and shards, t3.small client; same AZ, private IPs; `scripts/run-bench.sh`.

Watch: UPDATE p99 after replication (M3); throughput vs number of coordinators (M5).
