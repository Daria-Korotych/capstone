# M5 runbook

One section per scaling failure. The source of truth for the cluster is the coordinator's `GET /ring`, then `scripts/m5/shard2.sh status` for the ASGs. M4 alerts ([M4 runbook](../m4/runbook.md)) still apply. Architecture: [architecture.md](architecture.md).

## Setup for every section

```sh
source scripts/env.sh
out() { aws cloudformation describe-stacks --stack-name "$1" --region "$AWS_REGION" \
  --query "Stacks[0].Outputs[?OutputKey=='$2'].OutputValue" --output text; }
export KV_URL=$(out kv-app CoordinatorUrl)
export KV_SHARD2_ASGS=$(out kv-app Shard2AsgNames)
export KV_PROM_URL=$(out kv-monitoring PrometheusUrl)
export KV_TOKEN=$(scripts/m4/issue-token.sh autoscaler admin "*" 10800)   # 3 h, admin only
ring() { curl -s -H "Authorization: Bearer $KV_TOKEN" "$KV_URL/ring" | jq; }
source scripts/m3/ec2-ssh.sh; trap ec2_ssh_close EXIT   # ec2_ssh <Name tag> <command>
```

- `ring` → `shards`, `previous` (non-null only during or after a failed migration), `migration.state` (`idle` / `running` / `failed`), `copied`, `skipped`, `total`, `error`.
- `scripts/m5/shard2.sh status` → per ASG: desired capacity and instance lifecycle states.
- Controller decisions: the JSONL log it was started with (default `docs/m5/evidence/autoscaler-<UTC>.jsonl`).

## Stuck migration

- **Means:** `migration.state` is `failed`, or `running` for much longer than expected (idle: 5 s for 2 494 keys; no load: 53 s for 52 597; 32 YCSB threads: ~2 min 10 s for ~52 600, [migrations](evidence/bench/migrations.md)). The controller stops on `failed` and waits for a person.
- **Safe meanwhile:** `previous` is kept, so a key whose owner changed is read from both owners and the newest version wins (503 if either shard has no read quorum); writes go to the new owner. Nothing is terminated.
- **Confirm:**
  1. `ring`: `error` names the cause, usually `<shard>: no alive leader` or a 503 after 3 retries.
  2. `curl -s "$KV_URL/shards" | jq '.[] | {shard_id, replicas: [.replicas[] | {replica_id, role, alive}]}'`: every shard in `previous ∪ shards` needs an alive leader.
  3. Coordinator log: `ec2_ssh kv-dev-coordinator 'sudo docker logs --since 15m kv 2>&1 | grep -E "migration failed|purge of"'`.
  4. Panel 8 flat at 0 while `kv_migration_active` = 1: the copy is not progressing.
- **Recover:**
  1. Bring the missing leader back: `ec2_ssh kv-dev-<shard>-r1 sudo /usr/local/bin/kv-run`. Never scale shard-2 to 0 while it is in `previous` or `shards`: it may hold the only copy of half the keys.
  2. Rerun the same ring: `python -m kv.autoscaler --do rebalance` (or via the agent: a `rebalance` proposal, then `scripts/m5/approve.sh <id>`). Copying is idempotent: already moved keys come back as `skipped`.
  3. If the failed action was a scale-down, finish it with `python -m kv.autoscaler --do scale_down` once `ring` shows `idle`.
  4. Giving up a failed scale-up: `--do scale_down` directly. It drains what shard-2 accepted meanwhile and terminates nothing if the drain fails.
- Demo of this exact path (leader stopped mid scale-down, `none`, then `rebalance`): [evidence/ops-demo.md](evidence/ops-demo.md), rows 2–3b.

## PUT /ring answers 409

- **Means:** a migration is running, or it has just turned `idle` and its purge is still running. A new ring during the purge could drop keys, so the coordinator refuses.
- **Do:** wait and retry. The controller already retries 409 until its migration timeout (30 min). By hand: poll `ring` until `idle`, wait a few seconds, retry.

## ASG did not come up

- **Means:** `scale_up` failed with `shard-2 has no leader with 3 alive after 600s`. Normal boot is 115 s ([evidence](evidence/asg-boot.txt)). The ring was not changed.
- **Confirm:**
  1. `scripts/m5/shard2.sh status`: desired 1 on all three? Instances `InService` or stuck `Pending`?
  2. Instance count: a 10th EC2 in the sandbox is killed within seconds. Count with `aws ec2 describe-instances --filters Name=instance-state-name,Values=pending,running --query 'length(Reservations[].Instances[])'`; `kv-bench` running at 2 shards makes 9.
  3. Instance up but not in `/shards`: `ec2_ssh kv-dev-shard-2-r1 'sudo docker logs --tail 50 kv'` (image pull, tags read from IMDS, coordinator unreachable).
  4. ASG activity: `aws autoscaling describe-scaling-activities --auto-scaling-group-name <name> --max-items 5`.
- **Recover:**
  1. Cause fixed and instances alive: rerun `python -m kv.autoscaler --do scale_up` (it re-suspends `ReplaceUnhealthy`/`AZRebalance` and is idempotent).
  2. Giving up: `scripts/m5/shard2.sh down`. Safe only because shard-2 is not in the ring yet: check `ring` first.

## Controller died mid-action

- **Means:** laptop slept, credentials expired, Ctrl-C, or `failed` in the log. The controller keeps no state of its own: every step is visible in `/ring` and the ASGs.
- **Find the step:**

| `ring` | `shard2.sh status` | Where it stopped | Do |
|---|---|---|---|
| `shards` [shard-1], `idle` | desired 1 | scale-up before `PUT /ring` | `--do scale_up` |
| [shard-1, shard-2], `running` / `idle` | desired 1 | scale-up after `PUT /ring` | nothing; wait for `idle` |
| [shard-1], `running` / `idle`, shard-2 still in `/shards` | desired 1 | scale-down before termination | `--do scale_down` (moves no keys if already idle) |
| [shard-1], `idle` | desired 0, instances terminating | scale-down during termination | `--do scale_down` |
| any, `failed` | any | migration failed | [Stuck migration](#stuck-migration) |

- The lock is held only during one action and released by the OS when the process dies. Restart `--loop` only after the table says "nothing"; a restart resets the 2 min and 10 min windows.

## Proposal stuck in `executing`

- **Means:** `approve.sh` crashed or was killed between running the action and writing the result. A second `approve.sh` refuses it: `proposal <id> is already executing`.
- **Do:** find out what really happened (`ring`, `shard2.sh status`, the controller log), then edit `~/.cache/kv/proposals/<id>.json` by hand: set `status` to `executed` or `failed`, set `result` to the action's exit code (integer, 0 = ok) if known, and add a separate `"note": "manual reset: <why>"`. For a new attempt ask the agent for a fresh proposal; never reset to `proposed`.

## Laptop calls time out

- **Means:** `ConnectTimeout` from the controller, `approve.sh`, curl or Grafana, often every few minutes and also when idle. Every port is open only to the deploy-time `OperatorCidr` (/32).
- **Check first:** `curl -s https://checkip.amazonaws.com` against the stack's `OperatorCidr` parameter. In the M5 session the operator's public IP rotated between addresses of the provider's pool, and part of the "coordinator overloaded" signal was this.
- **Do:** use a network with a stable public IP, or redeploy the stacks with the new /32 (manual deploy takes it from checkip; CI: `scripts/push-session-creds.sh` updates the `OPERATOR_CIDR` secret). Only then read timeouts as overload.

## Deploy

- **Scale down to 1 shard before any deploy.** `deploy-app.sh` refuses unless `/health` shows `ring` `["shard-1"]` and `migration` `idle`:

| It says | Do |
|---|---|
| migration is running | wait for `idle`, retry |
| drain first (ring has shard-2, or migration `failed`) | `python -m kv.autoscaler --do scale_down`; if it fails: [Stuck migration](#stuck-migration) |
| no migration state | the running image predates the check: drain, then delete `kv-monitoring` and `kv-app` once |
| cannot read the ring | fix access, or `FORCE_RESET=1` and lose shard-2's keys. It overrides nothing else |

- **The CI deploy is not protected.** It runs with `FORCE_RESET=1` (its runner cannot reach the coordinator first), so at 2 shards it silently loses shard-2's keys. Scale down first.
- **"Close CI access" is red:** the guard refused (migration not `idle`, or an older image without `/health.migration`), so the runner's /32 rule is still open. Bring the migration to `idle` and rerun the deploy; a successful deploy without `CiCidr` removes the rule.
- **Stop the controller during a deploy.** A `--loop` running against a stack being replaced would act on half-built state.
- **First M5 deploy over an M4 `kv-app`:** `deploy-app.sh` refuses (`must output 3 Shard2AsgNames`). Delete the stacks by hand once (`kv-monitoring`, then `kv-app`): CloudFormation would otherwise create the replacements before deleting the 7 old instances and hit the 9-instance cap.
- Delete `kv-bench` before a deploy: at 1 shard a deploy already uses 5 + 4 replacements = 9.

## YCSB profile interrupted

- Ctrl-C on `scaling-bench.sh` stops the local script only; YCSB may keep running on `kv-bench` (`timeout` + `docker run` over SSH). Stop it: `aws cloudformation delete-stack --stack-name kv-bench --region "$AWS_REGION"` (the profile keeps the stack between runs anyway; delete it at the end).
- The next profile refuses to start unless the ring is `["shard-1"]`: wait for the controller's scale-down or run `--do scale_down`.

## Control questions (spec §10)

| # | Question | Answer | Where |
|---|---|---|---|
| 1 | Metrics for stateful vs stateless | Stateless: CPU, RPS. Stateful: latency and data size, because scaling moves data. We scale on p99 (the M4 SLI), not CPU | [ADR-0019](../adr/0019-scaling-metric-and-thresholds.md) |
| 2 | Rebalancing difficulties and how to reduce impact | Write races with the copy, deleted keys resurrecting, reads before the key arrives. Background copy with original HLC + LWW, tombstones in the scan, reads from both owners, purge only after `idle`. Measured: p99 ~2× for ~2 min under 32 threads, 0 errors | [ADR-0020](../adr/0020-rebalancing-algorithm.md), [benchmark](benchmark.md) |
| 3 | How consistent hashing limits movement | 1 → 2 moved 2 494 of 5 001 keys (idle) and 52 597 of 105 001 (ops demo): ~½, not all | [ADR-0006](../adr/0006-hash-function-and-vnodes.md), [sizes.md](evidence/rebalance/sizes.md), [panel 6](evidence/grafana/panel-6-keys-per-replica.png), [ops-demo](evidence/ops-demo.md) |
| 4 | Horizontal vs vertical | Horizontal: shards, with key migration and a 9-EC2 cap. Vertical is out of scope (`m5.large` refused in the sandbox). Measured: a second shard cut p99 only 10–22 %, consistent with the coordinator being the limit, so the next step would be vertical or more coordinators | [ADR-0019](../adr/0019-scaling-metric-and-thresholds.md), [benchmark](benchmark.md) |
| 5 | Risks of aggressive scale-down | Flapping, keys moving back and forth, data loss if terminated before drain. Guard: 10 min below 75 ms, 5 min cooldown, drain before terminate. Measured: no flapping in 3 profiles | [ADR-0019](../adr/0019-scaling-metric-and-thresholds.md), [benchmark](benchmark.md) |
| 6 | Zero downtime on add / remove | Writes never stop, reads ask both owners. 0 YCSB errors through 3 migrations under load; 5 000 / 5 000 keys read back after 1 → 2 → 1 | [ADR-0020](../adr/0020-rebalancing-algorithm.md), [benchmark](benchmark.md), [sizes.md](evidence/rebalance/sizes.md) |
| 7 | What the agent proposes and why behind approval | `scale_up`, `scale_down`, `rebalance`, `none` with cited PromQL. No KV token, no execution; `approve.sh` re-checks evidence and asks a person, because metrics are untrusted input and the agent cannot see everything (it once proposed `none` correctly while a leader was down) | [ADR-0021](../adr/0021-ops-agent-autonomy.md), [ops-demo](evidence/ops-demo.md) |
| 8 | Comparison with M2 | Throughput −51…−59 %, p99 ×1.3–3, 0 errors; most of the cost is M3 replication and M4 auth/observability; shard-2 adds little, consistent with one coordinator being the bottleneck | [benchmark](benchmark.md#comparison-with-m2-control-question-8) |
