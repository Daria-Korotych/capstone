# M4 architecture

M3 cluster (coordinator + 2 shards × 3 replicas, 7 × t3.micro) plus a monitoring host (`t3.small`, stack `kv-monitoring`) and an MCP server on the operator's laptop. Decisions: [ADR-0014](../adr/0014-metrics-and-sli.md) metrics, [ADR-0015](../adr/0015-slo.md) SLO, [ADR-0016](../adr/0016-observability-stack.md) stack and pool size, [ADR-0017](../adr/0017-hlc-and-lww.md) HLC/LWW, [ADR-0018](../adr/0018-agent-boundaries-mcp.md) agent boundaries. Replication itself is unchanged from [M3](../m3/architecture.md).

```mermaid
flowchart TB
    subgraph Laptop["Operator laptop"]
        Agent["Claude Code"]:::client
        MCP["python -m kv.mcp<br/>stdio, agent JWT"]:::client
        Key["~/.config/kv/jwt-ed25519.pem<br/>issue-token.sh"]:::client
    end
    subgraph VPC["VPC 10.20.0.0/16"]
        subgraph AZA["us-east-1a · kv-dev-public-1"]
            C["coordinator :8080<br/>JWT check, ring, W/R,<br/>/metrics, /sd/targets"]:::coord
            S1L["shard-1-r1 (leader)<br/>HLC"]:::leader
            S1B["shard-1-r2"]:::shard
            S2L["shard-2-r1 (leader)<br/>HLC"]:::leader
            S2B["shard-2-r2"]:::shard
            M["kv-monitoring<br/>Prometheus :9090<br/>Grafana :3000, 3 alerts"]:::mon
        end
        subgraph AZB["us-east-1b · kv-dev-public-2"]
            S1C["shard-1-r3"]:::shard
            S2C["shard-2-r3"]:::shard
        end
    end
    Agent --> MCP
    Key -. "signs" .-> MCP
    MCP -->|"Bearer JWT, :8080"| C
    C -->|"write, W"| S1L
    C -->|"write, W"| S2L
    C -.->|"read, R of 3"| S1B
    S1L -->|"replicate"| S1B
    S1L -->|"replicate"| S1C
    S2L -->|"replicate"| S2B
    S2L -->|"replicate"| S2C
    M -->|"GET /sd/targets every 30 s"| C
    M -.->|"scrape /metrics every 5 s"| C
    M -.->|"scrape /metrics :8081"| S2C
    Op((Operator browser)) -->|"OperatorCidr only"| M

    classDef coord fill:#c8f7c5,stroke:#2e7d32,color:#000
    classDef leader fill:#f7e3c5,stroke:#e65100,color:#000
    classDef shard fill:#c5d8f7,stroke:#1565c0,color:#000
    classDef mon fill:#e8c5f7,stroke:#6a1b9a,color:#000
    classDef client fill:#eeeeee,stroke:#616161,color:#000
```

Prometheus scrapes all 7 processes; the diagram draws two scrape arrows to stay readable.

## Who can talk to whom

| To | Port | Allowed from | Auth |
|---|---|---|---|
| coordinator `/tables/*` | 8080 | `OperatorCidr`, `CiCidr` | Ed25519 JWT with scope |
| coordinator `/health`, `/metrics`, `/sd/targets`, `/shards` | 8080 | same + shard SG + monitoring SG | none (SG only) |
| replicas | 8081 | coordinator SG, shard SG, monitoring SG | none (SG only) |
| Grafana / Prometheus | 3000 / 9090 | `OperatorCidr` | Grafana: anonymous Viewer; admin password only in `/root/grafana-admin` on the host |

## Write path with trace ID

```mermaid
sequenceDiagram
    participant K as client / MCP
    participant C as coordinator
    participant L as leader
    participant F as followers
    K->>C: PUT item, Authorization: Bearer JWT, optional X-Trace-Id
    Note over C: verify signature, exp, aud, iss, EdDSA<br/>scope write + table glob, else 401 / 403
    Note over C: X-Trace-Id kept if it matches [A-Za-z0-9._-]{1,64}, else uuid4 hex
    C->>L: PUT /internal/items?w=2, X-Trace-Id
    L->>L: hlc = tick(), append, apply
    L->>F: POST /internal/replicate, X-Trace-Id of the batch's first entry
    F-->>L: 200 (follower observes hlc)
    L-->>C: 201, ETag = hlc
    C-->>K: 201, ETag = hlc, X-Trace-Id
```

- Every process logs one JSON line per request: `ts`, `level`, `logger`, `trace_id`, `msg`, `method`, `route` (template), `status`, `duration_ms`, `shard`, `replica`, `pk_hash`. No values, raw pk or tokens; `httpx`/`httpcore` are held at WARNING because their INFO lines carry the URL with the key.
- Find one request on AWS: `scripts/m4/trace.sh <trace_id>` (SSH to all 7 hosts, exact `trace_id` match, sorted by `ts`). Example: [evidence/trace](evidence/trace/20261211T143325Z.txt).
- Reads: R replicas in parallel; a transport error falls back to the next eligible replica of the shard (`kv_read_fallbacks_total`); the winner is `lww(hlc, replica_id)`; stale replicas get read repair. GET returns `ETag` = hlc and `X-Kv-Written-At` (ISO time from the HLC's physical part).

## Monitoring

- Targets: coordinator `GET /sd/targets` (`http_sd_config`: itself + live replicas, labels `role`, `shard`, `replica`). New M5 nodes appear without config changes.
- Config from repo `monitoring/`, baked into images by CI (tag = SHA). Nothing is edited on the host.
- Dashboard "KV cluster", 6 panels: live replicas, latency p50/p95/p99 + replicate p99, throughput, error rate + 5xx by reason + fallbacks, lag, keys and reads per replica. Screenshots: [evidence/grafana](evidence/grafana/).
- Alerts (evaluated every 10 s, UI only): `ReplicaDown`, `ReplicationLagHigh`, `HighP99`. What to do: [runbook](runbook.md).
- The monitoring host is replaced on every new image tag or coordinator IP: Prometheus history and the Grafana admin password reset. Delete `kv-monitoring` before `kv-app` (it imports `kv-app` SG exports).

## Control questions (spec §9)

| # | Question | Answer | Where |
|---|---|---|---|
| 1 | Which metrics, which are SLIs, why not all | 10 metrics; 3 SLIs (latency, availability, lag); the rest explain causes. No host saturation (no node_exporter) | [ADR-0014](../adr/0014-metrics-and-sli.md) |
| 2 | SLO and where the numbers come from | p99 ≤ 150 ms, ≥ 99.5 % success, lag ≤ 5 s, 1 h window; from the M3 benchmark (t8 p99 68–99.6 ms, t32 390–730 ms) | [ADR-0015](../adr/0015-slo.md) |
| 3 | How a failure is detected and how long it takes | missed heartbeats → dead after 6 s → scrape ≤ 5 s → eval ≤ 10 s → `for` 15 s = two 10 s evals ⇒ ≤ ~41 s. Measured: AWS 36 s, compose 39 s | [ADR-0016](../adr/0016-observability-stack.md), [evidence/alerts](evidence/alerts/) |
| 4 | Vector clocks vs timestamps | HLC + LWW, tie-break `replica_id`. Lost: detection of concurrent writes; the slower writer loses silently (test pins it) | [ADR-0017](../adr/0017-hlc-and-lww.md) |
| 5 | Which tools are exposed, which not | `kv_exists`, `kv_read`, `kv_create`, `kv_delete`. Not: table create/delete, `/shards`, `/internal/*`, bulk, scan | [ADR-0018](../adr/0018-agent-boundaries-mcp.md) |
| 6 | How the agent is authorized, can it delete | JWT `read write`, tables `agent_*`, 1 h, checked by the coordinator; `delete` only with the operator token | [ADR-0018](../adr/0018-agent-boundaries-mcp.md) |
| 7 | Prompt injection in data | `kv_read` returns `untrusted: true`, the tool description says not to follow instructions in `item`, and the scope caps the damage | [ADR-0018](../adr/0018-agent-boundaries-mcp.md); demo transcript `evidence/mcp-demo.md` pending (operator) |
| 8 | Logs, metrics, traces: what exists, what is missing | metrics + JSON logs with trace ID across coordinator → leader → followers. Missing: central log store, trace visualisation, host saturation metrics | this page, [ADR-0014](../adr/0014-metrics-and-sli.md) |
