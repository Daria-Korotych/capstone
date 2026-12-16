# Ops agent demo (2026-12-15/16, sandbox)

Claude Code headless, `--agent ops`, only the four `mcp__kv-ops__*` tools, no KV token, `--loop` stopped. Every action was run by a person with `scripts/m5/approve.sh <id>`. Transcripts: `ops-demo-*.txt`; proposals with their final status: `proposals/`.

| # | Situation | Agent proposal | Human / outcome |
|---|---|---|---|
| 0 | idle, 1 shard | `none` (no traffic, already at minimum) | — |
| 1 | spike load on 1 shard, `HighP99` firing | `scale_up` (p99 598 ms, 2-min min 494 ms) | first approval from a non-interactive shell → no `y` read → `rejected`, nothing ran; fresh proposal approved → `executed`, ring 1 → 2 |
| 2 | 10 min without traffic on 2 shards | `scale_down` (no data = low, cooldown passed, 6/6 replicas up, warned about flapping) | approved after the shard-2 leader container was stopped on purpose: approve showed `MISMATCH` on `up` and `kv_replica_up` (6 → 5); action failed with `migration failed: shard-2: no alive leader`, nothing terminated, previous ring kept, 5000/5000 test keys still readable |
| 3 | migration `failed`, leader down | `none` — a retry would fail without the leader and cooldown had not passed; asked to start r1 first | leader restarted |
| 3b | migration `failed`, leader back, cooldown passed | `rebalance` (52 597 keys still outside the ring) | approved → `executed`, shard-1 back to 105 001 keys; then `--do scale_down` removed shard-2 |

Observations:
- Anonymous Grafana Viewer can read `/api/prometheus/grafana/api/v1/rules` (200); `KV_GRAFANA_TOKEN` was not needed.
- The agent once quoted evidence with a query slightly different from the one it ran and said so itself; the 20 % evidence re-check is the guard for exactly this.
- `.mcp.json` is shared, so the data-agent `kv` server also tried to start in the ops process and failed without its env; the ops agent could not use it anyway (tool allow-list).
