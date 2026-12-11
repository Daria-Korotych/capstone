# M4 evidence

Raw captured output; files are not edited after capture. Notes that correct them live here.

| Path | What | Run |
|---|---|---|
| [alerts/aws-20261211T144927Z.txt](alerts/aws-20261211T144927Z.txt) | `scripts/m4/demo-alerts.sh aws`: ReplicaDown 36 s, ReplicationLagHigh 80 s, HighP99 124 s, all Resolved; Grafana state history | AWS, 2026-12-11 |
| [alerts/compose-20261211T125643Z.txt](alerts/compose-20261211T125643Z.txt) | `scripts/m4/demo-alerts.sh compose`: same three alerts on a laptop | compose, 2026-12-11 |
| [trace/20261211T143325Z.txt](trace/20261211T143325Z.txt) | `scripts/m4/trace.sh aws-demo-1`: one PUT across coordinator, leader and 2 followers | AWS, 2026-12-11 |
| [pool/20261211T143752Z/](pool/20261211T143752Z/) | `scripts/m4/pool-bench.sh`: pool 20 / 40 / 128 at t8 and t32 ([ADR-0016](../../adr/0016-observability-stack.md)) | AWS, 2026-12-11 |
| [grafana/](grafana/) | Grafana screenshots, see below | AWS, 2026-12-11 |

## Corrections

- **ReplicaDown bound is ≤ ~41 s, not 36 s.** The compose file says "39 s … budget 36 s / over the 36 s budget". That budget was wrong: Grafana evaluates every 10 s, so `for: 15s` needs two evaluations (20 s): 6 s dead_after + ≤ 5 s scrape + ≤ 10 s eval + 20 s = 41 s. 39 s is inside it. The AWS run already uses 41 s.
- "Resolved" in the state history shows as `Normal (NoData)`: the alert expressions keep only matching series, so a healthy cluster returns no data, which the rules map to OK.

## Grafana screenshots

- [1-alert-rules.png](grafana/1-alert-rules.png): 3 provisioned rules, evaluated every 10 s; HighP99 Firing during a 32-thread load.
- [2-dashboard-top.png](grafana/2-dashboard-top.png): panels 1–4 over 30 min with three t32 load windows.
- [3-dashboard-bottom.png](grafana/3-dashboard-bottom.png): panels 3–6.
- These screenshots predate the panel 4/5 axis fix; the dashboard in git no longer looks like this.
- Panel 4 read 0–10000 %: the 5xx share was a flat 0, and with no soft max uPlot pads a flat-zero range to 0..100, which `percentunit` prints as 10000 %. Fixed: the share has its own left axis, min 0, soft max 1 % (2× SLO), so the 0.5 % line is in view; reasons and fallbacks are req/s on the right axis.
- Panel 5 mixed seconds and records on one axis under the 5 s line. Fixed: seconds on the left (soft max 10 s), records on the right without the SLO line.
- Panel 6 shows one ~50k line, not a defect: the 6 `kv_replica_items` series overlap because the replicas hold equal key counts at this scale.
- Panel 1, shard-2 dips for one sample around 14:57 UTC: unexplained, not investigated.

## Pending

- Screenshots of the dashboard during each alert's demo window and of the alert History view: operator.
- `mcp-demo.md`: MCP transcript in Claude Code (spec R8 demo, 4 steps): operator and controller.
