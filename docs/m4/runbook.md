# M4 runbook

One section per Grafana alert (folder `kv`, evaluated every 10 s, UI only, no notifications). Rules: `monitoring/grafana/provisioning/alerting/rules.yml`. Dashboard: "KV cluster".

## Setup for every section

```sh
# AWS
source scripts/env.sh
URL=$(aws cloudformation describe-stacks --stack-name kv-app --region "$AWS_REGION" \
  --query "Stacks[0].Outputs[?OutputKey=='CoordinatorUrl'].OutputValue" --output text)
source scripts/m3/ec2-ssh.sh; trap ec2_ssh_close EXIT   # gives ec2_ssh <Name tag> <command>
# compose
URL=http://localhost:8080
```

- Replica view (no token, SG-protected): `curl -s "$URL/shards" | jq '.[] | {shard_id, replicas: [.replicas[] | {replica_id, role, alive, lag_records, lag_seconds}]}'`.
- One request across hosts: send it with `-H 'X-Trace-Id: <id>'`, then `scripts/m4/trace.sh <id>` (AWS). Compose: `docker compose logs --no-log-prefix | jq -Rc 'fromjson? | select(.trace_id == "<id>")'`.
- Not covered by any alert: the coordinator itself. If it dies, Prometheus loses both SD and the `kv_replica_*` series, the rules see no data and stay Normal. Check `curl -s "$URL/health"` when the dashboard goes blank.
- Not covered either: Prometheus itself. All three rules set `execErrState: OK`, so when Grafana cannot query Prometheus (container down, wrong URL) every rule shows Normal, not Error. Spot it by the rule's Health column in Alerting → Alert rules (anything but `ok`), or by Prometheus `/targets` (AWS: `http://<monitoring-ip>:9090/targets`; compose: `http://localhost:9090/targets`) not answering or not showing 7 targets up.

## ReplicaDown

- **Rule:** `kv_replica_up == 0`, `for` 15 s, severity `page`. Firing ≤ ~41 s after a replica stops heartbeating (6 s dead + ≤ 5 s scrape + ≤ 10 s eval + 20 s for two evals); measured 36 s AWS, 39 s compose.
- **Means:** the coordinator has had no heartbeat from `{shard}/{replica}` for 6 s. It is out of read sets and out of `/sd/targets`.
  - Follower down: reads and writes still succeed (W=2, R=2 with 2 of 3 left).
  - Leader down: that shard's writes return `503 leader_unavailable` (no failover in M4); reads still work.
- **Confirm:**
  1. Panel 1 "Live replicas per shard" < 3 for that shard.
  2. `/shards`: the replica has `alive: false`.
  3. AWS: `ec2_ssh kv-dev-<shard>-<replica> sudo docker ps -a --filter name=kv` (container exited?) and `sudo docker logs --tail 50 kv`. Compose: `docker compose ps <shard>-<replica>`.
  4. Container up but `alive` flaps: a catch-up longer than 6 s blocks the heartbeat loop (M3 carry-over, [ai-critique](ai-critique.md)); it clears when catch-up ends.
  5. Instance gone or stopped: `aws ec2 describe-instances --filters Name=tag:Name,Values=kv-dev-<shard>-<replica>`.
- **Recover:**
  1. Process died: AWS `ec2_ssh kv-dev-<shard>-<replica> sudo /usr/local/bin/kv-run`; compose `docker compose start <shard>-<replica>`.
  2. It replays its log, heartbeats, catches up from the leader. Alert Resolved within ~10–20 s (AWS demo: 10 s).
  3. Instance lost: redeploy `kv-app` (`scripts/deploy-app.sh <Owner> <ImageTag>`). This replaces all instances and wipes data (no EBS volume), then redeploy `kv-monitoring` (new coordinator IP).

## ReplicationLagHigh

- **Rule:** `kv_replica_lag_seconds > 5 and kv_replica_up == 1`, `for` 1 min, severity `ticket`. Dead replicas are excluded: `ReplicaDown` covers them.
- **Means:** a live follower is > 5 s behind its leader (freshness SLO). Lag comes from the leader's `follower_acks` on its heartbeat, so it updates every 2 s. The coordinator already skips followers with > 100 records lag (`KV_MAX_LAG`) for reads, so reads stay fresh while quorum reads have 2 other replicas.
- **Likely causes:** leader → follower traffic blocked (SG, iptables), follower overloaded, or a follower restarted with `KV_CATCHUP=false` on an idle shard (with write traffic the leader re-sends the gap, so this alone does not keep lag up).
- **Confirm:**
  1. Panel 5 "Replication lag": one replica's seconds line above 5 and rising, records line rising.
  2. `/shards`: `lag_seconds` and `lag_records` for that replica; `alive: true`.
  3. From the leader host: `ec2_ssh kv-dev-<shard>-r1 'sudo docker logs --since 2m kv 2>&1 | grep -c replicate'` and `sudo iptables -S DOCKER-USER` (a `DROP` to the follower's IP is the demo's cut).
  4. Follower logs: `ec2_ssh kv-dev-<shard>-<replica> 'sudo docker logs --since 2m kv 2>&1 | grep -E "WARNING|ERROR"'`.
- **Recover:**
  1. Remove the block: `ec2_ssh kv-dev-<shard>-r1 sudo iptables -D DOCKER-USER -d <follower ip> -j DROP` (or fix the SG).
  2. Check `/etc/kv.env` on the follower has `KV_CATCHUP=true`; else fix it and run `sudo /usr/local/bin/kv-run`.
  3. The leader's next push or the follower's catch-up closes the gap. Resolved within ~20 s (AWS demo: 17 s).
  4. Lag does not fall: restart the follower (`kv-run`); it replays and pulls `/internal/log` from the leader.

## HighP99

- **Rule:** `histogram_quantile(0.99, sum by (op, le) (rate(kv_request_duration_seconds_bucket[1m]))) > 0.15`, `for` 2 min, one instance per `op`, severity `ticket`. The 2 min `for` keeps single spikes quiet.
- **Means:** coordinator-side p99 of some `op` above the 150 ms SLO. The SLO holds up to 8 YCSB threads ([ADR-0015](../adr/0015-slo.md)); at 32 threads p99 is 390–730 ms by design.
- **Likely causes:** load above the SLO envelope (the coordinator is one uvicorn process and saturates one core, see [M3 benchmark](../m3/benchmark.md)); a slow leader (replicate p99 up); retries after a replica loss.
- **Confirm:**
  1. Panel 2: which `op` crossed the 150 ms line; is "leader replicate p99" up too (replication) or not (coordinator)?
  2. Panel 3: throughput jump at the same time = load.
  3. Panel 4: 5xx by reason and read fallbacks (a dying replica adds fallbacks and latency).
  4. Coordinator CPU: `ec2_ssh kv-dev-coordinator sudo docker stats --no-stream kv` (no host metrics in Prometheus, [ADR-0014](../adr/0014-metrics-and-sli.md)).
  5. A slow request: `scripts/m4/trace.sh <id>`; `duration_ms` per hop shows where the time went.
- **Recover:**
  1. Load: reduce client threads below 8, or stop the offending client. Resolved ~60 s after load stops (the 1 min rate window must drain).
  2. Replica trouble: follow ReplicaDown or ReplicationLagHigh first.
  3. Sustained need for more: a bigger coordinator instance (out of M4 scope).

## Monitoring host

- Grafana or Prometheus unreachable: the caller IP must be in the stack's `OperatorCidr` (manual deploy: your IP from checkip; CI: the `OPERATOR_CIDR` secret that `scripts/push-session-creds.sh` sets). Then `scripts/verify-monitoring.sh`.
- Admin login: anonymous Viewer needs none. The password is only in `/root/grafana-admin` on the host, and the monitoring SG has no port 22 by design: add a temporary 22/tcp rule for your /32 (`aws ec2 authorize-security-group-ingress`), read it with `ec2_ssh kv-dev-monitoring sudo cat /root/grafana-admin`, revoke the rule. A new host means a new password.
- Teardown: delete `kv-monitoring` before `kv-app` (it imports `kv-app` SG exports).
