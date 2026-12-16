# Migrations during the YCSB profiles (2026-12-15, sandbox)

Read by hand from `GET /ring` (`migration.started_at`, `finished_at`, `copied`, `skipped`, `total`) during the session; not exported by a script. Times UTC.

| Migration | Ring | Started | Finished | Duration | Copied | Skipped | Total scanned |
|---|---|---|---|---|---|---|---|
| Gradual scale-up, under load | 1 → 2 | 21:03:48 | 21:05:57 | 2 min 9 s | 51 073 | 1 524 | 105 001 |
| Spike scale-up, under load | 1 → 2 | 21:41:30 | 21:43:40 | 2 min 10 s | 51 158 | 1 439 | — |
| Manual scale-down after spike, no load | 2 → 1 | 22:22:47 | 22:23:40 | 53 s | 52 597 | — | — |
| Sustained scale-up, under load | 1 → 2 | 22:35:09 | 22:37:16 | 2 min 7 s | 51 103 | 1 494 | — |

- `—`: not noted in the session.
- Skipped = the new owner already had a newer version (LWW), i.e. keys written by YCSB after `PUT /ring`.
- Ops demo (later, see [../ops-demo.md](../ops-demo.md)): the `rebalance` after the failed drain ended with shard-1 back at 105 001 keys.
