# M5 architecture

- **What changed:** M4 cluster with an elastic shard-2. Shard-1 is 3 plain EC2; shard-2 is 3 Auto Scaling groups (min 0, max 1) that only the autoscaler on the operator's laptop scales.
- **Ring:** membership is explicit (`PUT /ring`); keys move in the background on every ring change.
- **Agent:** proposes actions; only a person executes them.
- **Decisions:** [ADR-0019](../adr/0019-scaling-metric-and-thresholds.md) metric and thresholds, [ADR-0020](../adr/0020-rebalancing-algorithm.md) rebalancing, [ADR-0021](../adr/0021-ops-agent-autonomy.md) agent autonomy.
- **Unchanged from [M4](../m4/architecture.md):** replication, HLC, observability. Control questions: [runbook](runbook.md#control-questions-spec-10).

```mermaid
flowchart TB
    subgraph Laptop["Operator laptop (session credentials)"]
        AS["autoscaler --loop<br/>p99 every 30 s, admin JWT"]:::client
        Agent["Claude Code --agent ops"]:::client
        OPS["python -m kv.opsmcp<br/>4 tools, no KV token"]:::client
        AP["approve.sh &lt;id&gt;<br/>re-check evidence, y/N"]:::client
        P[("~/.cache/kv/proposals")]:::client
    end
    subgraph VPC["VPC 10.20.0.0/16"]
        C["coordinator :8080<br/>ring: shards / previous / migration<br/>/data/ring.json"]:::coord
        subgraph S1["shard-1 · 3 EC2 (always on)"]
            S1L["r1 leader"]:::leader
            S1F["r2, r3"]:::shard
        end
        subgraph S2["shard-2 · 3 ASG, min 0 max 1"]
            S2L["r1 leader"]:::leader
            S2F["r2, r3"]:::shard
        end
        M["kv-monitoring<br/>Prometheus + Grafana<br/>8 panels, 3 alerts"]:::mon
    end
    ASG{{"AWS Auto Scaling API"}}
    AS -->|"PromQL p99"| M
    AS -->|"GET/PUT /ring, DELETE /shards"| C
    AS -->|"set-desired-capacity 0/1"| ASG
    ASG -.-> S2
    Agent --> OPS
    OPS -->|"read-only PromQL, alerts"| M
    OPS -->|"propose_action"| P
    AP -->|"reads"| P
    AP -->|"autoscaler --do action"| AS
    C -->|"scan old owner"| S1L
    C -->|"import with original hlc"| S2L
    C -->|"items, W/R"| S1L
    C -->|"items, W/R"| S2L

    classDef coord fill:#c8f7c5,stroke:#2e7d32,color:#000
    classDef leader fill:#f7e3c5,stroke:#e65100,color:#000
    classDef shard fill:#c5d8f7,stroke:#1565c0,color:#000
    classDef mon fill:#e8c5f7,stroke:#6a1b9a,color:#000
    classDef client fill:#eeeeee,stroke:#616161,color:#000
```

## Instance budget (sandbox cap: 9 EC2)

| State | EC2 | Count |
|---|---|---|
| 1 shard (after every deploy) | coordinator, monitoring, 3 × shard-1 | 5 |
| 2 shards | + 3 × shard-2 | 8 |
| 2 shards + YCSB | + `kv-bench` | 9 |
| Deploy at 1 shard | 5 + 4 CloudFormation replacements | 9 |

- Hence 1 ↔ 2 shards only, and deploy = reset at 1 shard: a deploy at 2 shards would need 12.
- ASG processes `ReplaceUnhealthy` and `AZRebalance` are suspended: a dead leader is not replaced by an empty instance tagged `leader` (no failover, as in M4).
- Shard-2 boot, `set-desired-capacity 1` → 3 alive replicas with correct tags in `/shards`: 115 s ([evidence](evidence/asg-boot.txt)).

## Ring and migration

- `GET /ring` → `{shards, previous, migration: {state, copied, skipped, total, started_at, finished_at, error}}`. `PUT /ring {shards}` → 202; 409 while a migration (or its purge) runs; 400 for an empty set or a shard without a live leader and 3 live replicas. Scope `admin`.
- Heartbeats no longer add a shard to the ring. Start: `KV_RING_SHARDS=shard-1`; state persists in `/data/ring.json`; a coordinator restart with `previous != null` reruns the migration (idempotent).
- Writes go to the owner by `shards`. While `previous` is set, a key whose owner changed is read from the owner by `previous`, then from the owner by `shards`; the newest version by LWW wins, tombstones included. Either shard without a read quorum → 503.
- After `failed`, the same set is a retry and keeps `previous`; any other set makes the failed set the new `previous`, because it already holds acknowledged writes.

```mermaid
sequenceDiagram
    participant A as autoscaler
    participant G as ASG
    participant C as coordinator
    participant O as old owner (leader)
    participant N as new owner (leader)
    A->>G: set-desired-capacity 1 (×3)
    A->>C: GET /shards until shard-2 has a leader and 3 alive (≤ 10 min)
    A->>C: PUT /ring [shard-1, shard-2]
    Note over C: previous ← shards, shards ← new, state running<br/>settle = max(2 × replicate_timeout, connect + 2 × read timeout)
    loop pages of 500
        C->>O: GET /internal/scan?after=cursor (latest version incl. tombstones)
        C->>N: POST /internal/import (original hlc, replica_id; LWW; W=2)
        N-->>C: copied / skipped
    end
    Note over C: previous ← null, state idle
    C->>O: POST /internal/purge {shards} on every replica
    A->>C: GET /ring until idle (≤ 30 min)
```

- Scale-down is the same procedure in reverse, then `set-desired-capacity 0`, wait for termination, `DELETE /shards/shard-2`. Termination never happens before `idle`; `deploy-app.sh` checks the same through `migration` in `/health`.
- Failure (no leader, 503 after 3 retries) → `failed`, `previous` kept, reads keep asking both owners; the controller stops and waits for a person; retry = `rebalance` (same set).

## Autoscaler

| State | Condition | Action |
|---|---|---|
| 1 shard | p99 > 150 ms for 2 min | scale up |
| 2 shards | p99 < 75 ms (or no data) for 10 min | scale down |
| any | migration running, or < 5 min since the last action ended | nothing |
| any | observation failed after 3 tries in one tick | skip the tick, reset windows |

- p99 = max by `op` of the `HighP99` alert expression. One action at a time (lock file); every decision and error goes to a JSONL log.
- `--do scale_up|scale_down|rebalance` runs one action (used by `approve.sh`). Transport errors inside an action are retried until its deadline.

## Ops agent

- `.claude/agents/ops.md`: tools are only `mcp__kv-ops__get_alerts`, `query_metrics`, `shard_sizes`, `propose_action`. No Bash, no Edit, no KV token.
- A proposal is a JSON file (`action`, `reasoning`, `evidence[]` = PromQL + value). `approve.sh` re-runs every query, marks mismatches, asks `y/N`, then runs `autoscaler --do`. Statuses: `proposed` → `rejected` / `executing` → `executed` / `failed`. Demo: [evidence/ops-demo.md](evidence/ops-demo.md).

## Who can talk to whom (changes since M4)

| To | Port | Allowed from | Auth |
|---|---|---|---|
| coordinator `GET/PUT /ring` | 8080 | `OperatorCidr`, `CiCidr` | JWT scope `admin` |
| coordinator `DELETE /shards/{id}` | 8080 | `OperatorCidr`, `CiCidr`, shard SG | none (SG only, like the rest of `/shards`) |
| coordinator and replicas `/version` | 8080 / 8081 | as `/health` | none (SG only) |
| replicas `/internal/scan`, `/internal/import`, `/internal/purge` | 8081 | coordinator SG, shard SG | none (SG only) |
| AWS Auto Scaling API | — | laptop | sandbox session credentials |

- `OperatorCidr` is one /32 fixed at deploy. If the operator's public IP changes, laptop calls time out: see [runbook](runbook.md#laptop-calls-time-out).

## Monitoring

- Dashboard "KV cluster" gains panel 7 "Scaling vs p99" (`kv_ring_shards`, `kv_migration_active` over p99) and panel 8 "Migration progress" (copied / skipped per minute). Screenshots: [evidence/grafana](evidence/grafana/) (times Europe/Warsaw).
- Shard-2 replicas appear in Prometheus through `/sd/targets` without config changes: 1 + 3 × ring shards targets.
