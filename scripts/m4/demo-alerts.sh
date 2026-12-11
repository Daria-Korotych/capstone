#!/usr/bin/env bash
# Usage: demo-alerts.sh [compose | aws <Owner>]. Spec R11: each of the three Grafana alerts reaches Firing, then Resolved.
# Prints UTC timestamps for the action, Pending, Firing, recovery and Resolved of every alert. No tokens are printed.
# Signs a bench token with the private key at $KV_JWT_KEY (default ~/.config/kv/jwt-ed25519.pem).
# compose: needs KV_JWT_PUBLIC_KEY (the value the stack was started with) and the stack up with prometheus and grafana.
# ReplicationLagHigh: a follower restarted with KV_CATCHUP=false is back in sync after the first write (the leader
# re-sends the gap), so the demo drops leader -> follower traffic instead; heartbeats keep the follower alive.
# compose only: DEMO_COORDINATOR_CPUS=<n> caps the coordinator during HighP99, because a laptop outruns the t3 hosts the
# 150 ms SLO was measured on; unset, the demo runs uncapped.
# aws: the load runs on the kv-bench host, which must already be up with the YCSB image:
# KEEP_STACK=1 scripts/run-bench.sh <Owner> leaves it so. Delete kv-bench by hand afterwards.
set -euo pipefail

usage() { echo "usage: demo-alerts.sh [compose | aws <Owner>]" >&2; exit 2; }
mode="${1:-compose}"
case "$mode" in
  compose) tools="curl jq docker" ;;
  aws) [ $# -eq 2 ] || usage; owner=$2; tools="curl jq aws ssh ssh-keygen" ;;
  *) usage ;;
esac
for tool in $tools; do
  command -v "$tool" >/dev/null || { echo "DEMO FAILED: $tool is required" >&2; exit 1; }
done

dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
down_victim=shard-2-r3
lag_victim=shard-1-r3
lag_leader=shard-1-r1
firing_state=Alerting
poll_interval_s=1
clean_timeout_s=180
down_firing_timeout_s=90
down_resolved_timeout_s=90
lag_firing_timeout_s=300
lag_resolved_timeout_s=240
p99_firing_timeout_s=360
p99_resolved_timeout_s=240
ready_timeout_s=60
down_budget_s=41    # heartbeat -> dead 6 + scrape 5 + eval 10 + for 15 s rounded up to the next 10 s eval (20)
lag_threads=8
p99_threads=32
prepare_threads=8
demo_records=5000
demo_operations=100000000
load_workload=m2-a
ycsb_image=capstone-ycsb
load_name=kv-demo-load
token_ttl_s=3600
bench_scopes="read write admin"
all_tables="*"
alerts_path=/api/prometheus/grafana/api/v1/alerts
history_path=/api/v1/rules/history    # readable by the anonymous Viewer
rule_uids="kv-replica-down kv-replication-lag-high kv-high-p99"

step() { printf '\n== %s\n' "$*"; }
fail() { echo "DEMO FAILED: $*" >&2; exit 1; }
stamp() { date -u +%Y-%m-%dT%H:%M:%SZ; }
mark() { printf '%s  %s\n' "$(stamp)" "$*"; }
[ "$mode" != compose ] || [ -n "${KV_JWT_PUBLIC_KEY:-}" ] || fail "set KV_JWT_PUBLIC_KEY (the value the stack was started with)"
token=$("$dir/issue-token.sh" bench "$bench_scopes" "$all_tables" "$token_ttl_s") || fail "cannot issue the bench token"

# --- mode adapters: the only code that differs between compose and aws ---
if [ "$mode" = compose ]; then
  base=http://localhost:8080
  grafana=http://localhost:3000
  kill_replica() { docker compose kill "$1" >/dev/null; }
  start_replica() { docker compose start "$1" >/dev/null; }
  load_start() { # <threads>
    local network
    network=$(docker inspect -f '{{range $name, $_ := .NetworkSettings.Networks}}{{$name}}{{end}}' \
      "$(docker compose ps -q coordinator)")
    # YCSB echoes its command line, token included, to stderr only.
    docker run -d --rm --name "$load_name" --network "$network" "$ycsb_image" -t -P "/workloads/$load_workload" \
      -threads "$1" -p recordcount="$demo_records" -p operationcount="$demo_operations" \
      -p kv.url=http://coordinator:8080 -p kv.token="$token" >/dev/null 2>&1
  }
  load_prepare() {
    local network
    network=$(docker inspect -f '{{range $name, $_ := .NetworkSettings.Networks}}{{$name}}{{end}}' \
      "$(docker compose ps -q coordinator)")
    docker run --rm --network "$network" "$ycsb_image" -load -P "/workloads/$load_workload" -threads "$prepare_threads" \
      -p recordcount="$demo_records" -p kv.url=http://coordinator:8080 -p kv.token="$token" 2>/dev/null \
      | grep -E '^\[OVERALL\], (RunTime|Throughput)' || true
  }
  load_stop() { docker stop "$load_name" >/dev/null 2>&1 || true; }
  partition() { # <add|heal>: drop leader -> $lag_victim traffic inside the leader's network namespace
    local flag=-I
    [ "$1" = heal ] && flag=-D
    docker run --rm --cap-add NET_ADMIN --network "container:$(docker compose ps -q "$lag_leader")" alpine:3 \
      sh -c "apk add -q iptables >/dev/null 2>&1 && iptables $flag OUTPUT -d $lag_victim -j DROP" >/dev/null 2>&1
  }
  coordinator_cpus() { # <n | 0 for no cap>
    docker update --cpus "$1" "$(docker compose ps -q coordinator)" >/dev/null
  }
  close_mode() { :; }
else
  source "$dir/../env.sh"
  "$dir/../check-session.sh" >/dev/null
  source "$dir/../m3/ec2-ssh.sh"
  stack_output() { # <stack> <key>
    aws cloudformation describe-stacks --stack-name "$1" --region "$AWS_REGION" \
      --query "Stacks[0].Outputs[?OutputKey=='$2'].OutputValue" --output text
  }
  base=$(stack_output kv-app CoordinatorUrl)
  grafana=$(stack_output kv-monitoring GrafanaUrl)
  kill_replica() { ec2_ssh "kv-dev-$1" sudo docker kill kv >/dev/null; }
  start_replica() { ec2_ssh "kv-dev-$1" sudo /usr/local/bin/kv-run >/dev/null; }
  bench_host=kv-dev-bench
  kv_url="http://$(stack_output kv-app CoordinatorPrivateIp):8080"
  ec2_ssh "$bench_host" docker image inspect "$ycsb_image" >/dev/null 2>&1 \
    || fail "$bench_host with $ycsb_image not found: run KEEP_STACK=1 scripts/run-bench.sh $owner first"
  # YCSB echoes its command line, token included, to stderr only.
  load_start() { # <threads>
    load_stop    # a container left by a crashed run would make "docker run --name" fail silently
    ec2_ssh "$bench_host" docker run -d --rm --name "$load_name" "$ycsb_image" -t -P "/workloads/$load_workload" \
      -threads "$1" -p recordcount="$demo_records" -p operationcount="$demo_operations" \
      -p kv.url="$kv_url" -p kv.token="$token" >/dev/null 2>&1
  }
  load_prepare() {
    ec2_ssh "$bench_host" docker run --rm "$ycsb_image" -load -P "/workloads/$load_workload" -threads "$prepare_threads" \
      -p recordcount="$demo_records" -p kv.url="$kv_url" -p kv.token="$token" 2>/dev/null \
      | grep -E '^\[OVERALL\], (RunTime|Throughput)' || true
  }
  partition() { # <add|heal>
    local flag=-I victim_ip
    [ "$1" = heal ] && flag=-D
    victim_ip=$(aws ec2 describe-instances --region "$AWS_REGION" --filters "Name=tag:Name,Values=kv-dev-$lag_victim" \
      Name=instance-state-name,Values=running --query 'Reservations[0].Instances[0].PrivateIpAddress' --output text)
    ec2_ssh "kv-dev-$lag_leader" "sudo iptables $flag DOCKER-USER -d $victim_ip -j DROP"
  }
  load_stop() { ec2_ssh "$bench_host" docker rm -f "$load_name" >/dev/null 2>&1 || true; }
  coordinator_cpus() { :; }
  close_mode() { ec2_ssh_close; }
fi
# --- end adapters ---

cleanup() {
  status=$?
  load_stop
  if [ "$status" -ne 0 ]; then
    echo "restoring $down_victim" >&2
    start_replica "$down_victim" || true
  fi
  partition heal 2>/dev/null || true
  [ -z "${DEMO_COORDINATOR_CPUS:-}" ] || coordinator_cpus 0 || true
  close_mode
}
trap cleanup EXIT

# "none" when Grafana holds no instance of the alert or cannot be reached; Alerting wins over Pending when several exist.
alert_state() { # <alertname>
  curl -sf "$grafana$alerts_path" | jq -r --arg name "$1" '
    [.data.alerts[] | select(.labels.alertname == $name) | .state] as $s
    | if ($s | index("Alerting")) then "Alerting" elif ($s | index("Pending")) then "Pending" else "none" end' || echo none
}
grafana_ready() { curl -sf "$grafana$alerts_path" >/dev/null; }
cluster_ready() {
  curl -sf "$base/shards" | jq -e 'length == 2 and all(.[]; (.replicas | length) == 3 and all(.replicas[]; .alive))'
}
wait_for() { # <description> <timeout_s> <command...>
  local what=$1 limit=$2; shift 2
  local deadline=$((SECONDS + limit))
  until "$@" >/dev/null 2>&1; do
    [ "$SECONDS" -lt "$deadline" ] || fail "timeout waiting for $what"
    sleep "$poll_interval_s"
  done
}
state_is() { [ "$(alert_state "$1")" = "$2" ]; }
state_is_not_alerting() { [ "$(alert_state "$1")" != "$firing_state" ]; }

# Polls until the alert is Alerting, stamping the first Pending. Sets seconds_to_firing relative to action_at.
watch_firing() { # <alertname> <timeout_s>
  local name=$1 deadline=$((SECONDS + $2)) state seen_pending=false
  while :; do
    state=$(alert_state "$name")
    if [ "$state" = Pending ] && [ "$seen_pending" = false ]; then
      seen_pending=true; mark "$name Pending"
    fi
    if [ "$state" = "$firing_state" ]; then
      mark "$name Firing"
      seconds_to_firing=$((SECONDS - action_at))
      return 0
    fi
    [ "$SECONDS" -lt "$deadline" ] || fail "$name did not reach Firing within $2 s (last state: $state)"
    sleep "$poll_interval_s"
  done
}
watch_resolved() { # <alertname> <timeout_s>
  local name=$1 recovery_at=$SECONDS
  wait_for "$name to resolve" "$2" state_is_not_alerting "$name"
  mark "$name Resolved ($((SECONDS - recovery_at)) s after recovery)"
}
action() { action_at=$SECONDS; mark "ACTION $*"; }

demo_start_ms=$(($(date -u +%s) * 1000))
step "0. cluster ready, no alert firing"
wait_for "grafana" "$ready_timeout_s" grafana_ready
wait_for "all replicas alive" "$ready_timeout_s" cluster_ready
for name in ReplicaDown ReplicationLagHigh HighP99; do
  wait_for "$name to be quiet" "$clean_timeout_s" state_is_not_alerting "$name"
done
mark "grafana: $(curl -sf "$grafana$alerts_path" | jq -r '.data.alerts | length') alert instances"

step "1. ReplicaDown: kill $down_victim"
action "kill $down_victim"
kill_replica "$down_victim"
watch_firing ReplicaDown "$down_firing_timeout_s"
echo "ReplicaDown: Firing $seconds_to_firing s after the kill (budget $down_budget_s s)"
[ "$seconds_to_firing" -le "$down_budget_s" ] || echo "NOTE: over the $down_budget_s s budget"
mark "RECOVERY start $down_victim"
start_replica "$down_victim"
watch_resolved ReplicaDown "$down_resolved_timeout_s"
wait_for "all replicas alive" "$ready_timeout_s" cluster_ready

step "2. ReplicationLagHigh: cut $lag_leader -> $lag_victim under write load"
mark "load: create and fill the table ($demo_records records)"
load_prepare
mark "load: $lag_threads threads, mixed reads and writes"
load_start "$lag_threads"
sleep 5
action "drop $lag_leader -> $lag_victim traffic"
partition add
watch_firing ReplicationLagHigh "$lag_firing_timeout_s"
echo "ReplicationLagHigh: Firing $seconds_to_firing s after the partition"
mark "RECOVERY heal the partition, stop load"
partition heal
load_stop
watch_resolved ReplicationLagHigh "$lag_resolved_timeout_s"
wait_for "all replicas alive" "$ready_timeout_s" cluster_ready

step "3. HighP99: $p99_threads YCSB threads"
if [ -n "${DEMO_COORDINATOR_CPUS:-}" ]; then
  coordinator_cpus "$DEMO_COORDINATOR_CPUS"
  mark "coordinator capped at $DEMO_COORDINATOR_CPUS cpus"
fi
action "start $p99_threads-thread load"
load_start "$p99_threads"
watch_firing HighP99 "$p99_firing_timeout_s"
echo "HighP99: Firing $seconds_to_firing s after the load started"
mark "RECOVERY stop load"
load_stop
watch_resolved HighP99 "$p99_resolved_timeout_s"

step "4. Grafana state history (UTC, prev -> next)"
for uid in $rule_uids; do
  # Times are in microseconds; the text starts with "<title> {labels} - <values>".
  curl -sf "$grafana$history_path?ruleUID=$uid&from=$demo_start_ms" | jq -r '
    .data.values as [$t, $text, $prev, $next] | range($t | length) as $i
    | "\($t[$i] / 1000000 | floor | strftime("%Y-%m-%dT%H:%M:%SZ"))  \($text[$i] | split(" - ")[0])  \($prev[$i]) -> \($next[$i])"' \
    | sort || echo "$uid: no state history"
done
echo "DEMO OK"
