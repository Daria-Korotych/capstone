# M4 evidence

Raw captured output; files are not edited after capture. Notes that correct them live here.

| Path | What | Run |
|---|---|---|
| [alerts/aws-20261211T144927Z.txt](alerts/aws-20261211T144927Z.txt) | `scripts/m4/demo-alerts.sh aws`: ReplicaDown 36 s, ReplicationLagHigh 80 s, HighP99 124 s, all Resolved; Grafana state history | AWS, 2026-12-11 |
| [alerts/compose-20261211T125643Z.txt](alerts/compose-20261211T125643Z.txt) | `scripts/m4/demo-alerts.sh compose`: same three alerts on a laptop | compose, 2026-12-11 |
| [trace/20261211T143325Z.txt](trace/20261211T143325Z.txt) | `scripts/m4/trace.sh aws-demo-1`: one PUT across coordinator, leader and 2 followers | AWS, 2026-12-11 |
| [pool/20261211T143752Z/](pool/20261211T143752Z/) | `scripts/m4/pool-bench.sh`: pool 20 / 40 / 128 at t8 and t32 ([ADR-0016](../../adr/0016-observability-stack.md)) | AWS, 2026-12-11 |
| [mcp-demo.md](mcp-demo.md) | MCP in Claude Code: create/read ok, delete 403, other table 403, prompt injection read as data | compose, 2026-12-11 |
| [grafana/](grafana/) | Grafana screenshots, see below | AWS, 2026-12-11 |

## Corrections

- **ReplicaDown bound is ≤ ~41 s, not 36 s.** The compose file says "39 s … budget 36 s / over the 36 s budget". That budget was wrong: Grafana evaluates every 10 s, so `for: 15s` needs two evaluations (20 s): 6 s dead_after + ≤ 5 s scrape + ≤ 10 s eval + 20 s = 41 s. 39 s is inside it. The AWS run already uses 41 s.
- "Resolved" in the state history shows as `Normal (NoData)`: the alert expressions keep only matching series, so a healthy cluster returns no data, which the rules map to OK.

## Grafana screenshots

- [1-alert-rules.png](grafana/1-alert-rules.png): 3 provisioned rules, evaluated every 10 s; HighP99 Firing during a 32-thread load.
- [2-dashboard-top.png](grafana/2-dashboard-top.png): panels 1–4 over 30 min with three t32 load windows.
- [3-dashboard-bottom.png](grafana/3-dashboard-bottom.png): panels 3–6.
- [4-demo-dashboard-top.png](grafana/4-demo-dashboard-top.png), [5-demo-dashboard-bottom.png](grafana/5-demo-dashboard-bottom.png): the AWS alert demo window, 15:45–16:00 CET (14:45–15:00 UTC). Shard-2 drops to 2 live replicas around 14:49:40–14:50:15 UTC (ReplicaDown); shard-1/r3 lag in records climbs to ~3000 from 14:51 to 14:52:30 UTC (ReplicationLagHigh); p99 of get and put sits at 400–500 ms from 14:52:40 to 14:55:30 UTC (HighP99). Panel 6 shows the 6 key series rising together from ~26k to ~50k during the data load, which confirms they overlap.
- [6-history-replicadown.png](grafana/6-history-replicadown.png): Pending 14:49:53, Alerting 14:50:13, Normal 14:50:23 UTC; the kill was at 14:49:37, so 36 s to Alerting.
- [9-history-lag.png](grafana/9-history-lag.png): Pending 14:51:16 (lag 5.02 s), Alerting 14:52:16 (lag 64.5 s), Normal 14:52:36 UTC; the partition started at 14:50:57.
- [7-history-p99-get.png](grafana/7-history-p99-get.png), [8-history-p99-put.png](grafana/8-history-p99-put.png): the demo cycle Pending 14:52:40/50, Alerting 14:54:40/50, Normal 14:55:40 UTC; the later three cycles (15:00–15:24 UTC) are the pool benchmark's t32 runs, where HighP99 fired on its own.
- Screenshot times are the operator's browser time, CET = UTC+1. Alert labels in 6 and 9 still show `role=coordinator, exported_role=follower`; `honor_labels: true` fixes that in git.
- These screenshots predate the panel 4/5 axis fix; the dashboard in git no longer looks like this.
- Panel 4 read 0–10000 %: the 5xx share was a flat 0, and with no soft max uPlot pads a flat-zero range to 0..100, which `percentunit` prints as 10000 %. Fixed: the share has its own left axis, min 0, soft max 1 % (2× SLO), so the 0.5 % line is in view; reasons and fallbacks are req/s on the right axis.
- Panel 5 mixed seconds and records on one axis under the 5 s line. Fixed: seconds on the left (soft max 10 s), records on the right without the SLO line.
- Panel 6 shows one ~50k line, not a defect: the 6 `kv_replica_items` series overlap because the replicas hold equal key counts at this scale.
- Panel 1, shard-2 dips for one sample around 14:57 UTC: unexplained, not investigated.

