# Capstone

A light DynamoDB-like key-value store capstone for Cloud Architectures 2026/27. Infrastructure is CloudFormation, deployed into the AWS Academy sandbox.

## Prerequisites

1. AWS Academy: Cloud Architecting course, Sandbox Environment. Click Start Lab, open AWS Details, copy the AWS CLI block and paste the block into `~/.aws/credentials`. The credentials rotate every session; never commit them.
2. AWS CLI v2 and `jq` on the PATH.
3. Python virtualenv with the template tools: `python3.12 -m venv .venv && .venv/bin/pip install -e '.[dev]'`. Run it in the repository root. Python 3.12 is required (macOS ships an older python3). The scripts call `.venv/bin/cfn-lint` and `.venv/bin/cfn-flip` directly.
4. Region is `us-east-1`, set in `scripts/env.sh`; the scripts need no other configuration.

A sandbox session lasts 3 hours, and project resources do not survive the end of a session: after End Lab and a new Start Lab, `kv-network` was gone (`docs/sandbox.md`, run 2026-11-12T20:25:23Z). Run the deploy below at the start of every session.

## Bring it up

```sh
scripts/deploy-network.sh <Owner>
```

Creates or updates the `kv-network` stack from `infra/network.yaml`, tagged `Project=capstone-kv`, `Milestone=m1`, `Owner=<Owner>`. Re-running it on an existing stack is a no-op.

## Deploy

1. Start Lab, then `pbpaste > ~/.aws/credentials`.
2. `scripts/push-session-creds.sh`
3. Merge to `main` (deploys automatically), or run the "Deploy" workflow with an image SHA.

## Verify

```sh
scripts/verify-network.sh   # 11 checks, expect 11 PASS
scripts/m1/verify-iam.sh       # lints infra/iam.yaml and checks it against the IAM policy simulator, expect all PASS
```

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

## CI

`.github/workflows/ci.yml` runs ruff, pytest, cfn-lint, OpenAPI and OpenSpec validation, then builds the image and pushes `ghcr.io/daria-korotych/capstone:<sha>` on `main` or manual run (pushes touching only `*.md`, `docs/`, `openspec/` skip CI, so no deploy). After the first push, make the package public once: GitHub → Packages → capstone → Package settings → Change visibility.

## What changed in M1

- Network stack `kv-network`: one VPC, two public and two private subnets, see [docs/network.md](docs/network.md) and [infra/network.yaml](infra/network.yaml).
- Read-only IAM template [infra/iam.yaml](infra/iam.yaml); it cannot be deployed in the sandbox, see [docs/m1/labrole.md](docs/m1/labrole.md).
- Sandbox limits and facts (session length, credit ceiling, allowed regions): [docs/sandbox.md](docs/sandbox.md).
- Quotas and the M2 budget estimate: [docs/m1/quotas.md](docs/m1/quotas.md), [docs/m1/budget.md](docs/m1/budget.md).
- Recreatability proof (delete, create, verify; drift check): [docs/m1/recreate-log.md](docs/m1/recreate-log.md), raw output in [docs/m1/evidence/recreate](docs/m1/evidence/recreate).
- Architecture decisions: [ADR-0001 access control](docs/adr/0001-access-control-model.md), [ADR-0002 IaC tool](docs/adr/0002-iac-tool.md), [ADR-0003 stack layout](docs/adr/0003-stack-layout.md), [ADR-0004 CIDR scheme](docs/adr/0004-cidr-scheme.md).
- OpenSpec change with proposal, design, specs and tasks: [openspec/changes/archive/2026-11-13-m1-infrastructure-setup](openspec/changes/archive/2026-11-13-m1-infrastructure-setup).
