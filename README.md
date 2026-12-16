# Capstone

A light DynamoDB-like key-value store for Cloud Architectures 2026/27. A coordinator routes table/item requests to 1–2 shards via a consistent-hashing ring with explicit membership, and an autoscaler adds or drains shard-2 on p99; each shard is 3 replicas with a leader log and W/R quorum (Python 3.12 + FastAPI, one Docker image).
Runs on EC2 via CloudFormation in the AWS Academy sandbox; GitHub Actions does CI/CD.
Docs: [architecture M5](docs/m5/architecture.md), [runbook M5](docs/m5/runbook.md), [architecture M4](docs/m4/architecture.md), [runbook M4](docs/m4/runbook.md), [architecture M3](docs/m3/architecture.md), [architecture M2](docs/m2/architecture.md), [API contract](api/openapi.yaml).

## Prerequisites

1. AWS Academy: Cloud Architecting course, Sandbox Environment. Click Start Lab, open AWS Details, copy the AWS CLI block and paste the block into `~/.aws/credentials`. The credentials rotate every session; never commit them.
2. AWS CLI v2 and `jq` on the PATH.
3. Python virtualenv with the template tools: `python3.12 -m venv .venv && .venv/bin/pip install -e '.[dev]'`. Run it in the repository root. Python 3.12 is required (macOS ships an older python3). The scripts call `.venv/bin/cfn-lint` and `.venv/bin/cfn-flip` directly.
4. Region is `us-east-1`, set in `scripts/env.sh`; the scripts need no other configuration.
5. JWT signing keys (once per laptop): `scripts/m4/make-keys.sh` writes `~/.config/kv/jwt-ed25519.pem` (private, outside the repo) and prints `KV_JWT_PUBLIC_KEY=...`. Export that line in every shell that runs compose or a deploy script. CI needs the same pair: GitHub variable `KV_JWT_PUBLIC_KEY`, secret `KV_JWT_PRIVATE_KEY`.

A sandbox session lasts 3 hours, and project resources do not survive the end of a session: after End Lab and a new Start Lab, `kv-network` was gone (`docs/sandbox.md`, run 2026-11-12T20:25:23Z). Run the deploy below at the start of every session.

## Run locally

```sh
export KV_JWT_PUBLIC_KEY=...             # line printed by scripts/m4/make-keys.sh
docker compose up --build -d
scripts/smoke.sh http://localhost:8080   # expect SMOKE OK (also checks 401 without a token, 403 on a missing scope)
scripts/m3/demo-failover.sh              # stale read with R=1, repaired with R=2
scripts/m4/demo-alerts.sh compose        # each of the 3 alerts goes Firing, then Resolved (~6 min)
.venv/bin/pytest -q                      # tests
```

Grafana: http://localhost:3000 (anonymous Viewer, dashboard "KV cluster"); Prometheus: http://localhost:9090. `/tables/*` needs a token: `curl -H "Authorization: Bearer $(scripts/m4/issue-token.sh operator 'read write delete admin' '*' 3600)" ...`.

Compose starts the coordinator and 6 replicas (2 shards × 3). Default quorum is W=2, R=2. Change it with `KV_W=.. KV_R=.. docker compose up -d --no-deps --force-recreate coordinator`; `scripts/m3/set-quorum.sh <Owner> <W> <R>` does the same on AWS (SSH, kv-app stack).

## Bring it up

1. Start Lab, then `pbpaste > ~/.aws/credentials`.
2. `scripts/deploy-network.sh <Owner>` creates or updates `kv-network` from `infra/network.yaml` (tags `Project=capstone-kv`, `Milestone=m1`, `Owner=<Owner>`); re-running is a no-op.

## Deploy

App stack `kv-app` (`infra/app.yaml`: coordinator + 3 shard-1 replicas on EC2, shard-2 as 3 Auto Scaling groups at 0 after every deploy). Scale down to 1 shard and stop the autoscaler before any deploy ([runbook](docs/m5/runbook.md#deploy)). Either way:

1. CI: `scripts/push-session-creds.sh`, then merge to `main` (deploys automatically) or run the "Deploy" workflow with an image SHA.
2. Manual: `KV_JWT_PUBLIC_KEY=... scripts/deploy-app.sh <Owner> <ImageTag>`, then `scripts/deploy-monitoring.sh <Owner>` (stack `kv-monitoring`: Prometheus + Grafana on one `t3.small`, ports 3000/9090 open to your IP only; prints `GrafanaUrl`).

Redeploy `kv-monitoring` after every `kv-app` deploy (new coordinator IP; CI does it). Teardown: delete `kv-monitoring` before `kv-app`.

## Verify

```sh
scripts/verify-network.sh   # 11 checks, expect 11 PASS
scripts/verify-app.sh       # app stack checks, expect all PASS
scripts/m3/demo-failover.sh aws <Owner>   # same demo against kv-app
scripts/verify-monitoring.sh # 1 + 3 × ring shards targets up, Grafana healthy, 3 alert rules loaded
scripts/m4/trace.sh <trace_id>            # one request's log lines from all hosts
scripts/m4/demo-alerts.sh aws <Owner>     # needs KEEP_STACK=1 scripts/run-bench.sh <Owner> first
scripts/m1/verify-iam.sh    # lints infra/iam.yaml and checks it against the IAM policy simulator, expect all PASS
```

## Benchmark

M5: `scripts/m5/scaling-bench.sh <Owner> gradual|spike|sustained` with the autoscaler running in another terminal (each profile starts from 1 shard; `SKIP_LOAD=1` from the second profile on; delete `kv-bench` at the end). Then `scripts/m5/export-series.sh <profile> <start-utc> <end-utc>` writes p99, throughput and ring size as CSV. Analysis: [docs/m5/benchmark.md](docs/m5/benchmark.md).

M4: `scripts/m4/pool-bench.sh <Owner>` (pool size 20 / 40 / 128 at t8 and t32); analysis in [ADR-0016](docs/adr/0016-observability-stack.md).

M3: `scripts/m3/bench.sh` (needs a deployed `kv-app`; runs W2/R2 and the W/R comparison, collects conntrack counts); analysis: [docs/m3/benchmark.md](docs/m3/benchmark.md).

M2: `scripts/run-bench.sh <Owner>` (needs a deployed `kv-app`; creates and deletes `kv-bench`) writes raw output to `docs/m2/evidence/bench/<timestamp>/`; analysis: [docs/m2/benchmark.md](docs/m2/benchmark.md).

## Network

VPC, subnets and routing: see [docs/network.md](docs/network.md).

```mermaid
flowchart TB
    Internet((Internet))
    IGW[Internet Gateway]
    subgraph VPC["VPC 10.20.0.0/16"]
        subgraph AZA["us-east-1a"]
            PUB1["kv-dev-public-1<br/>10.20.0.0/24"]:::public
            PRIV1["kv-dev-private-1<br/>10.20.10.0/24"]:::private
        end
        subgraph AZB["us-east-1b"]
            PUB2["kv-dev-public-2<br/>10.20.1.0/24"]:::public
            PRIV2["kv-dev-private-2<br/>10.20.11.0/24"]:::private
        end
        RTPUB["Public route table<br/>10.20.0.0/16 → local<br/>0.0.0.0/0 → IGW"]
        RTPRIV["Private route table<br/>10.20.0.0/16 → local"]
    end
    PUB1 --- RTPUB
    PUB2 --- RTPUB
    PRIV1 --- RTPRIV
    PRIV2 --- RTPRIV
    RTPUB -->|"0.0.0.0/0"| IGW
    IGW --> Internet

    classDef public fill:#c8f7c5,stroke:#2e7d32,color:#000
    classDef private fill:#f7c5c5,stroke:#c62828,color:#000
```

## Access

Read-only access is defined in `infra/iam.yaml`: the `ReadOnlyPolicy` policy and the `ReadOnlyRole` role, which the principal passed as the `TrustedPrincipalArn` parameter can assume. The sandbox deploy attempt passed `arn:aws:iam::<account>:root`, which means "the account": any principal in it whose own identity policy allows `sts:AssumeRole` on this role can take it; for "exactly one principal" pass a specific role ARN. A reviewer calls `sts:AssumeRole` and gets temporary credentials with view rights (network, project stacks, bucket metadata, alarms and the metric list, quotas) and no writes and no object contents; this beats a user group because the credentials expire instead of staying as permanent membership. The sandbox did not allow this stack to be created (`iam:CreatePolicy` is denied); details and the exact refusal text: [docs/m1/labrole.md](docs/m1/labrole.md#deploying-kv-iam).

## MCP

`python -m kv.mcp` is an MCP server (stdio) with 4 tools for AI agents: `kv_exists`, `kv_read`, `kv_create` (upsert), `kv_delete`. It calls the coordinator with a bearer JWT; the coordinator decides what is allowed ([ADR-0018](docs/adr/0018-agent-boundaries-mcp.md)): the agent token has `read write` on `agent_*` tables, so delete and other tables come back as 403 with "попроси людину". `kv_read` marks every result `untrusted: true`.

```bash
export KV_MCP_URL=http://localhost:8080
export KV_MCP_TOKEN=$(scripts/m4/issue-token.sh agent "read write" "agent_*" 3600)
```

`.mcp.json` registers the server as `kv` for Claude Code; start Claude Code from the repo root with the venv active (`python` must import `kv`). Never paste the token into the repo.

## Autoscaling and ops agent (M5)

Autoscaler, on the laptop with the session credentials (`pip install -e '.[ops]'`; setup as in the [runbook](docs/m5/runbook.md#setup-for-every-section)):

```sh
export KV_URL=<kv-app CoordinatorUrl> KV_PROM_URL=<kv-monitoring PrometheusUrl>
export KV_SHARD2_ASGS=<kv-app Shard2AsgNames>   # comma-separated
export KV_TOKEN=$(scripts/m4/issue-token.sh autoscaler admin "*" 10800)   # 3 h, admin only
python -m kv.autoscaler --loop                   # p99 every 30 s; up > 150 ms 2 min, down < 75 ms 10 min
python -m kv.autoscaler --do scale_up|scale_down|rebalance   # one action now
```

- Decisions go to `docs/m5/evidence/autoscaler-<UTC>.jsonl` (`--log-file` to change). Stop `--loop` during a deploy and during the agent demo.
- `scripts/m5/shard2.sh up|down|status` changes shard-2 capacity only, never the ring: `down` only after the ring is `[shard-1]`.

Ops agent: Claude Code with `.claude/agents/ops.md` and the `kv-ops` MCP server from `.mcp.json` (read-only, no KV token):

```sh
export KV_PROM_URL=... KV_GRAFANA_URL=<kv-monitoring GrafanaUrl>   # KV_PROPOSALS_DIR defaults to ~/.cache/kv/proposals
claude --agent ops                       # proposes scale_up / scale_down / rebalance / none with cited PromQL
scripts/m5/approve.sh <proposal-id>      # re-checks the evidence on live Prometheus, asks y/N, runs autoscaler --do
```

`approve.sh` needs the autoscaler env above. Demo transcript: [docs/m5/evidence/ops-demo.md](docs/m5/evidence/ops-demo.md).

## CI

`.github/workflows/ci.yml` runs ruff, pytest, cfn-lint, OpenAPI and OpenSpec validation, then builds the image and pushes `ghcr.io/daria-korotych/capstone:<sha>` on `main` or manual run (pushes touching only `*.md`, `docs/`, `openspec/` skip CI, so no deploy). After the first push, make the package public once: GitHub → Packages → capstone → Package settings → Change visibility.

## What changed in M5

- Shards scale 1 ↔ 2 on p99: shard-2 is 3 Auto Scaling groups (min 0, max 1) driven by `python -m kv.autoscaler` on the laptop; drain before terminate; deploy resets to 1 shard: [ADR-0019](docs/adr/0019-scaling-metric-and-thresholds.md).
- Explicit ring (`GET/PUT /ring`, state in `/data/ring.json`); keys move in the background with their original HLC under LWW, reads ask both owners and take the newest, then purge: [ADR-0020](docs/adr/0020-rebalancing-algorithm.md). 1 → 2 → 1 with 5 000 keys read back clean: [sizes](docs/m5/evidence/rebalance/sizes.md).
- `/version` on every node, `version` in `/health` and heartbeats, migration state in `/health`; `verify-app.sh` checks every ring replica against the deployed SHA. Dashboard panels 7 (shards and migration over p99) and 8 (migration progress).
- Ops agent proposes, a person approves: [ADR-0021](docs/adr/0021-ops-agent-autonomy.md), [demo](docs/m5/evidence/ops-demo.md).
- YCSB with autoscaling, 0 errors through 3 migrations under load; the second shard barely lowers p99, consistent with the single coordinator being the bottleneck: [benchmark](docs/m5/benchmark.md). Failure handling: [runbook](docs/m5/runbook.md). AI critique: [docs/m5/ai-critique.md](docs/m5/ai-critique.md). OpenSpec change: [openspec/changes/archive/2026-12-16-m5-autoscaling-rebalancing](openspec/changes/archive/2026-12-16-m5-autoscaling-rebalancing).
- `scripts/m3/*` and `scripts/m4/*` demo and bench scripts still name shard-2 hosts from the fixed 7-instance layout: they are historical and may fail while shard-2 is scaled to 0.

## What changed in M4

- Metrics on every process (`/metrics`), Prometheus + Grafana on a monitoring host, 6-panel dashboard, 3 alerts (`ReplicaDown`, `ReplicationLagHigh`, `HighP99`): [ADR-0014](docs/adr/0014-metrics-and-sli.md), [ADR-0016](docs/adr/0016-observability-stack.md), [runbook](docs/m4/runbook.md).
- SLO: p99 ≤ 150 ms, ≥ 99.5 % success, lag ≤ 5 s: [ADR-0015](docs/adr/0015-slo.md). Failure detection ≤ ~41 s, measured 36 s on AWS: [evidence](docs/m4/evidence/).
- JSON logs with a trace ID from coordinator to leader to followers; no values, raw keys or tokens in logs: [architecture](docs/m4/architecture.md).
- Versions are HLC, conflicts resolve by LWW on `(hlc, replica_id)`: [ADR-0017](docs/adr/0017-hlc-and-lww.md).
- `/tables/*` needs an Ed25519 JWT with scopes; MCP server with 4 tools, agent token without `delete`: [ADR-0018](docs/adr/0018-agent-boundaries-mcp.md). MCP demo in Claude Code, all 4 spec steps: [docs/m4/evidence/mcp-demo.md](docs/m4/evidence/mcp-demo.md).
- Reads fall back to the next replica on a transport error; internal HTTP pool 40 instead of 128, measured: [ADR-0016](docs/adr/0016-observability-stack.md#розмір-пулу-зєднань-r9a).
- AI critique and the three M3 items still open: [docs/m4/ai-critique.md](docs/m4/ai-critique.md). OpenSpec change: [openspec/changes/archive/2026-12-16-m4-observability-mcp](openspec/changes/archive/2026-12-16-m4-observability-mcp).

## What changed in M3

- Each shard is 3 replicas: fixed leader, append-only log `/data/log.jsonl`, followers apply by offset; W=2 writes, R=2 reads with read repair: [ADR-0010](docs/adr/0010-quorum-n-w-r.md), [ADR-0011](docs/adr/0011-replica-sync.md), [ADR-0012](docs/adr/0012-log-structure-and-ordering.md).
- Heartbeat every 2 s, dead after 6 s; lag from the leader's `follower_acks`; lagging replicas are skipped for reads: [ADR-0013](docs/adr/0013-replica-topology-and-membership.md).
- `infra/app.yaml`: 7 EC2 over two AZs, replica-to-replica port 8081, keep-alive pool and conntrack tuning: [architecture](docs/m3/architecture.md), [ADR-0008](docs/adr/0008-compute-and-exposure.md).
- Benchmark found two bugs (lag measurement, connection churn), both fixed: [docs/m3/benchmark.md](docs/m3/benchmark.md).
- AI critique: [docs/m3/ai-critique.md](docs/m3/ai-critique.md).
- OpenSpec change: [openspec/changes/archive/2026-12-11-m3-replication](openspec/changes/archive/2026-12-11-m3-replication).

## What changed in M2

- API contract: [api/openapi.yaml](api/openapi.yaml), [ADR-0005](docs/adr/0005-api-protocol.md).
- Coordinator, shards and hash ring in [src/kv/](src/kv/): [ADR-0006](docs/adr/0006-hash-function-and-vnodes.md), [ADR-0007](docs/adr/0007-partition-key-strategy.md).
- App stack [infra/app.yaml](infra/app.yaml): [architecture](docs/m2/architecture.md), [ADR-0008](docs/adr/0008-compute-and-exposure.md).
- CI/CD in [.github/workflows/](.github/workflows/): [ADR-0009](docs/adr/0009-ci-cd.md).
- YCSB baseline: [docs/m2/benchmark.md](docs/m2/benchmark.md).
- AI critique: [docs/m2/ai-critique.md](docs/m2/ai-critique.md); sandbox probes: [docs/m2/probes.md](docs/m2/probes.md).
- OpenSpec change: [openspec/changes/archive/2026-12-02-m2-sharding](openspec/changes/archive/2026-12-02-m2-sharding).

## What changed in M1

- Network stack `kv-network`: one VPC, two public and two private subnets, see [docs/network.md](docs/network.md) and [infra/network.yaml](infra/network.yaml).
- Read-only IAM template [infra/iam.yaml](infra/iam.yaml); it cannot be deployed in the sandbox, see [docs/m1/labrole.md](docs/m1/labrole.md).
- Sandbox limits and facts (session length, credit ceiling, allowed regions): [docs/sandbox.md](docs/sandbox.md).
- Quotas and the M2 budget estimate: [docs/m1/quotas.md](docs/m1/quotas.md), [docs/m1/budget.md](docs/m1/budget.md).
- Recreatability proof (delete, create, verify; drift check): [docs/m1/recreate-log.md](docs/m1/recreate-log.md), raw output in [docs/m1/evidence/recreate](docs/m1/evidence/recreate).
- Architecture decisions: [ADR-0001 access control](docs/adr/0001-access-control-model.md), [ADR-0002 IaC tool](docs/adr/0002-iac-tool.md), [ADR-0003 stack layout](docs/adr/0003-stack-layout.md), [ADR-0004 CIDR scheme](docs/adr/0004-cidr-scheme.md).
- OpenSpec change with proposal, design, specs and tasks: [openspec/changes/archive/2026-11-13-m1-infrastructure-setup](openspec/changes/archive/2026-11-13-m1-infrastructure-setup).
