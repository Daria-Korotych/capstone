# M5 benchmark: YCSB with autoscaling

- **What:** 3 load profiles on workload m2-a with `scripts/m5/scaling-bench.sh`, `autoscaler --loop` in a second terminal, runs 2026-12-15 (UTC). Every profile starts from 1 shard.
- **Build:** image `c6d8bc7`. The controller runs from the laptop, with fix `d5aaea1` from the gradual run on and `280d5c2` from the sustained run on.
- **Hosts:** t3.micro coordinator and replicas, t3.small YCSB client, 200 vnodes, 100 000 YCSB records.
- **Units:** latency in ms, throughput in ops/s.

## Verdict

- **Autoscaling works end to end:** 3 of 3 profiles scaled 1 → 2 on p99, moved ~half the keys under load, and **0 YCSB errors** in every run, migrations included.
- **The second shard did not fix p99.** At 32 threads p99 went from ~490 / ~600 ms (get / put, 1 shard) to ~435 / ~490 ms (2 shards): −10 to −22 %, throughput +1 to +4 %, still ~3× the 150 ms SLO. The data are consistent with the single coordinator being the bottleneck, not the shards (spec R8 risk). This is the main conclusion.
- **Migration doubles p99 for ~2 min:** ~950 ms get and put while ~52 600 of 105 001 keys change owner and pass through the same coordinator ([migrations.md](evidence/bench/migrations.md)).
- **Scale-up costs ~4 min** (2 min window + 115 s boot) before shard-2 serves anything, plus ~2 min of migration.

| Profile | Evidence | Controller log |
|---|---|---|
| Gradual 1 → 4 → 8 → 16 → 32 threads, 3 min each | [gradual-20261215T203746Z](evidence/bench/gradual-20261215T203746Z/) | [autoscaler-loop-2.jsonl](evidence/bench/autoscaler-loop-2.jsonl) |
| Spike 32 threads, 10 min | [spike-20261215T212951Z](evidence/bench/spike-20261215T212951Z/) | [autoscaler-loop-3.jsonl](evidence/bench/autoscaler-loop-3.jsonl), [manual-scale-down-after-spike.jsonl](evidence/bench/manual-scale-down-after-spike.jsonl) |
| Sustained 32 threads, 20 min, then 0 | [sustained-20261215T222543Z](evidence/bench/sustained-20261215T222543Z/) | [autoscaler-loop-4.jsonl](evidence/bench/autoscaler-loop-4.jsonl) |

- Each folder: YCSB output `m2-a-t*.txt`, `conditions.txt`, `shards.txt`, and `series/` (`p99.csv`, `throughput.csv`, `ring-shards.csv`; Prometheus `query_range`, step 15 s).
- The first gradual attempt ([gradual-20261215T195439Z](evidence/bench/gradual-20261215T195439Z/), log [autoscaler-loop.jsonl](evidence/bench/autoscaler-loop.jsonl)) was cut by a network drop and its scale-up failed on one `ConnectTimeout` (fixed in `d5aaea1`). Its numbers are not used.

## Graphs

All 3 profiles in one view, times Europe/Warsaw (UTC+1):

![Scaling vs p99](evidence/grafana/panel-7-scaling-vs-p99.png)

- Panel 7: p99 per op, ring shards (red) and `migration active` (purple). Each profile: p99 ~500 ms on 1 shard, a ~1 s hump during migration, ~430–490 ms on 2 shards.
- Throughput: [panel-3](evidence/grafana/panel-3-throughput.png). Keys per replica: [panel-6](evidence/grafana/panel-6-keys-per-replica.png). Migration rate: [panel-8](evidence/grafana/panel-8-migration-rate.png). Whole dashboard: [dashboard-full](evidence/grafana/dashboard-full.png).

## Timeline per profile (UTC, from `series/`, the controller logs and [migrations.md](evidence/bench/migrations.md))

| | Gradual | Spike | Sustained |
|---|---|---|---|
| Load on ¹ | 20:50:15 | 21:36:30 | 22:31:00 |
| p99 > 150 ms from | ~21:00:00, start of the 16-thread step | 21:36:30 (first sample) | 22:31:00 (first sample) |
| Ring 1 → 2 (migration `started_at`) | 21:03:48, during the 32-thread step | 21:41:30 | 22:35:09 |
| Load → ring 2 | — | 5 min 0 s | 4 min 9 s |
| `scale_up` finished (migration idle) | 21:06:13 | 21:43:41 | 22:37:23 |
| Migration under load (`started_at` → `finished_at`) | 2 min 9 s | 2 min 10 s | 2 min 7 s |
| Keys copied / skipped | 51 073 / 1 524 | 51 158 / 1 439 | 51 103 / 1 494 |
| Load off ¹ | 21:06:30 | 21:47:15 | 22:51:30 |
| Ring 2 → 1 | 21:27:45 (auto) | 22:22:47 (**manual** `--do`) | 23:02:45 (auto, 11 min 15 s after load off) |
| YCSB errors | 0 | 0 | 0 |

¹ Load on / off = first / last non-zero sample of `sum(rate(kv_requests_total[1m]))` (15 s step). With a 1 min rate window and a 15 s step, the first request is ≤ 15 s before "load on" and the last request is ~45–60 s before "load off". Ring 2 → 1 times are the first `ring-shards.csv` sample at 1, except the manual one (`started_at`).

- Expected floor for load → ring 2: 2 min window + 115 s boot ≈ 4 min. Sustained matches it. Spike is ~1 min later: the controller was restarted at ~21:37 UTC (session credential refresh), which restarts its 2 min window.
- Gradual scale-down took ~21 min after load off instead of ~11: one observation error at 21:16:45 reset the 10 min window (before fix `280d5c2`).
- Spike scale-down never came by itself: observation `ConnectTimeout`s every 2–9 min (7 in [autoscaler-loop-3.jsonl](evidence/bench/autoscaler-loop-3.jsonl)) kept resetting the 10 min window. It was done by hand with `--do scale_down`. Fix `280d5c2` (retry observation 3× within a tick) went in before the sustained run, whose scale-down then came on time.
- Each migration under load: LWW skipped 1 439–1 524 keys that already had a newer version on the new owner (writes routed there after `PUT /ring`) ([migrations.md](evidence/bench/migrations.md)); panel 8 shows these as the small yellow humps. That is the anti-goal guard working, not an error.
- Migration time is load-bound: idle, 2 494 of 5 001 keys moved in 5 s ([rebalance/sizes.md](evidence/rebalance/sizes.md)); without load, the manual scale-down after the spike moved 52 597 keys in 53 s; under 32 threads ~52 600 keys took ~2 min 10 s.

## p99 and throughput at 32 threads, by phase

Ranges (min–max) over the 15 s samples of `series/p99.csv` (coordinator-side p99, `rate[1m]`) and `series/throughput.csv` inside each UTC window; median in brackets (upper median: the higher of the two middle samples when their count is even). Windows skip the first ~45 s of load and the first minute after a migration, so `rate[1m]` does not mix phases.

| Phase | Profile | Window (UTC) | get p99 | put p99 | Throughput |
|---|---|---|---|---|---|
| 1 shard | spike | 21:37:15–21:41:15 | 484–543 (491) | 499–737 (625) | 136–148 (mean 142) |
| 1 shard | sustained | 22:31:45–22:35:00 | 484–496 (491) | 496–703 (595) | 140–149 (mean 145) |
| migration | spike | 21:41:45–21:43:45 | 499–971 (889) | 746–975 (945) | 103–138 (mean 115) |
| migration | sustained | 22:35:15–22:37:30 | 498–945 (919) | 734–981 (954) | 104–141 (mean 117) |
| migration | gradual | 21:04:00–21:06:15 | 496–961 (956) | 654–984 (973) | — (load ends inside it) |
| 2 shards | spike | 21:44:45–21:46:30 | 418–441 (430) | 474–488 (486) | 126–152 (mean 147) |
| 2 shards | sustained | 22:38:15–22:51:00 | 414–468 (441) | 482–499 (490) | 120–151 (mean 147) |

- No flapping: on 2 shards p99 stayed above 75 ms, so scale-down waited for the load to stop; on 1 shard p99 never dropped below 150 ms under load.
- Thresholds checked as ADR-0019 asks: 1 thread p99 21.6–24.1 ms (< 75), 32 threads 680–728 ms (> 150).

## Gradual: where throughput stops growing

| Threads | Shards | Throughput | READ p50 / p95 / p99 | UPDATE p50 / p95 / p99 | Errors |
|---|---|---|---|---|---|
| 1 | 1 | 102 | 7.0 / 8.6 / 24.1 | 11.7 / 13.2 / 21.6 | 0 |
| 4 | 1 | 185 | 16.6 / 22.7 / 48.1 | 24.6 / 33.0 / 60.0 | 0 |
| 8 | 1 | 182 | 36.4 / 46.8 / 73.7 | 48.8 / 62.2 / 90.8 | 0 |
| 16 | 1 | 157 | 82.9 / 133.0 / 200.7 | 104.6 / 161.4 / 244.0 | 0 |
| 32 | 1 → 2 (migration) | 123 | 199.9 / 549.4 / 680.4 | 245.6 / 592.9 / 728.1 | 0 |

- Throughput peaks at 4–8 threads and falls after: more clients only queue. That is one process saturating, the same shape as M2 and M3 (one uvicorn coordinator at ~100 % of a core in [M3](../m3/benchmark.md)).
- The scale-up fired at the 16-thread step, as designed (p99 > 150 ms first appears there).

## Comparison with M2 (control question 8)

Workload A. M2: 2 shards × 1 replica, 200 000 ops per run ([M2 benchmark](../m2/benchmark.md)). M3: 2 shards × 3, W2/R2 ([M3 benchmark](../m3/benchmark.md)). M5: 1 shard × 3 at t1/t8 (autoscaler only adds shard-2 above 150 ms), time-bounded runs.

| Threads | M2 throughput | M3 throughput | M5 throughput | M2 → M5 | READ p99 M2 → M5 | UPDATE p99 M2 → M5 |
|---|---|---|---|---|---|---|
| 1 | 250 | 138 | 102 | −59 % | 8.1 → 24.1 | 8.2 → 21.6 |
| 8 | 384 | 220–256 | 182 | −53 % | 55.8 → 73.7 | 58.4 → 90.8 |
| 32, gradual (1 → 2 during the run) | 293 | 165 | 123 | −58 % | 392.4 → 680.4 | 397.1 → 728.1 |
| 32, spike (half on 2 shards) | 293 | 165 | 137 | −53 % | 392.4 → 561.2 | 397.1 → 617.5 |
| 32, sustained (mostly 2 shards) | 293 | 165 | 143 | −51 % | 392.4 → 508.7 | 397.1 → 572.4 |
| Errors | 0 | 0–1 READ | 0 | | | |

**Where we lost**

- Throughput −51…−59 % and p99 ×1.3–3 against M2 at every thread count. Most of it predates M5: N=3 replication with W2/R2 (M3: −33…−60 %), then JWT, metrics and JSON logs on every request (M4). M5 adds 1-shard operation below the threshold, and the migration hump.
- A spike is served on 1 shard for ~4 min (window + boot), then at ~2× p99 for ~2 min of migration, before shard-2 helps at all.
- Shard-2 helps little: −10…−22 % p99, throughput flat. Adding shards cannot beat one coordinator process; the M2 "watch: throughput vs number of coordinators" item still stands.

**Where we won**

- 0 errors across all runs, through 3 migrations under 32 threads, plus 5 000 keys read back clean after 1 → 2 → 1 ([sizes.md](evidence/rebalance/sizes.md)).
- The shard count follows load without a person: 3 EC2 fewer whenever p99 is low, and no flapping.

## Caveats

- Measured with the old read rule (one read, previous owner only on a miss). Reads of moved keys now always ask both owners during a migration, so migration-phase get p99 may be higher. The final-review fixes were not re-run in AWS.
- Part of the "unstable coordinator" signal was the network, not overload: the operator's public IP rotated between addresses of the provider's pool, and the security groups allow only the deploy-time /32 `OperatorCidr`, so laptop → coordinator calls timed out intermittently, even when idle. The commit messages of `d5aaea1` and `280d5c2` blame the coordinator; that diagnosis is only partly right. The throughput plateau above is measured from the bench host inside the VPC, so it is not affected.
- One run per profile; differences under ~15 % are noise-level (M3 measured −14 % between two sessions of the same run).
- No CPU metrics per host (no node_exporter, [ADR-0014](../adr/0014-metrics-and-sli.md)): "coordinator-bound" rests on the flat throughput with 2× the shard capacity and on M3's `docker stats`, not on a measurement in this session.
