# Shard sizes before and after rebalancing (2026-12-15, sandbox)

5000 keys in table `m5` (+1 smoke key), `kv_replica_items` from Prometheus, all 3 replicas per shard equal.

| Step | shard-1 | shard-2 | Migration | Reads of 5000 keys |
|---|---|---|---|---|
| 1 shard, before scale-up | 5001 | 0 (not in ring) | — | — |
| after `--do scale_up` (1 → 2) | 2507 | 2494 | copied 2494 of 5001 scanned, 5 s; action 8.7 s | 5000 ok, 0 bad |
| after `--do scale_down` (2 → 1) | 5001 | terminated | copied 2494, 5 s; action 69 s incl. termination | 5000 ok, 0 bad |

Shard-2 boot via ASG (R10): 115 s from `set-desired-capacity 1` to 3 alive replicas with correct tags (see `../asg-boot.txt`).
