#!/usr/bin/env bash
# Usage: demo-failover.sh [compose|aws]. Spec R6: a follower misses a write, R=1 reads it stale, R=2 repairs it.
set -euo pipefail

mode="${1:-compose}"
case "$mode" in
  compose) ;;
  aws) echo "aws mode: Task 9" >&2; exit 2 ;;
  *) echo "usage: demo-failover.sh [compose|aws]" >&2; exit 2 ;;
esac

for tool in curl jq docker; do
  command -v "$tool" >/dev/null || { echo "DEMO FAILED: $tool is required" >&2; exit 1; }
done

base=http://localhost:8080
victim=shard-1-r3
victim_url=http://localhost:8093
leader_url=http://localhost:8091
max_key_probes=40
ready_timeout_s=40
repair_timeout_s=10
reads_at_weak_quorum=3
table="demo_$(date +%s)"
key=""
v1='{"v":"v1"}'
v2='{"v":"v2"}'

step() { printf '\n== %s\n' "$*"; }
fail() { echo "DEMO FAILED: $*" >&2; exit 1; }
json() { curl -s -w ' [HTTP %{http_code}]\n' "$@"; }
wait_for() { # <description> <command...>
  local what=$1; shift
  local deadline=$((SECONDS + ready_timeout_s))
  until "$@" >/dev/null 2>&1; do
    [ "$SECONDS" -lt "$deadline" ] || fail "timeout waiting for $what"
    sleep 1
  done
}

# --- mode adapters: the only code that differs between compose and aws ---
stop_replica() { docker compose stop "$1" >/dev/null; }
start_replica() { # <service> <catchup true|false>
  KV_R3_CATCHUP=$2 docker compose up -d --no-deps "$1" >/dev/null
}
set_quorum() { # <W> <R>
  KV_W=$1 KV_R=$2 docker compose up -d --no-deps --force-recreate coordinator >/dev/null
}
replica_item() { curl -s "$victim_url/internal/items/$table/$key"; }
leader_has() { curl -sf "$leader_url/internal/items/$table/$1" >/dev/null; }
replica_ready() { [ "$(curl -sf "$victim_url/health" | jq -r .ready)" = true ]; }
cluster_ready() {
  curl -sf "$base/shards" | jq -e 'length == 2 and all(.[]; (.replicas | length) == 3 and all(.replicas[]; .alive))'
}
# --- end adapters ---

get_value() { curl -s "$base/tables/$table/items/$key" | jq -r '.v // "none"'; }

step "0. cluster at W=2 R=2"
set_quorum 2 2
wait_for "all replicas alive" cluster_ready
json -X POST "$base/tables" -H 'content-type: application/json' -d "$(jq -cn --arg n "$table" '{name: $n, partition_key: "id"}')"
# The demo replica set is shard-1's: probe for a key that hashes to it.
for i in $(seq "$max_key_probes"); do
  candidate="k$i"
  curl -sf -X PUT "$base/tables/$table/items/$candidate" -H 'content-type: application/json' -d "$v1" >/dev/null
  if leader_has "$candidate"; then key=$candidate; break; fi
done
[ -n "$key" ] || fail "no key landed on shard-1 in $max_key_probes probes"
json -X PUT "$base/tables/$table/items/$key" -H 'content-type: application/json' -d "$v1"
echo "key $key lives on shard-1; GET: $(get_value)"

step "1. stop $victim"
stop_replica "$victim"

step "2. PUT v2 while $victim is down (W=2 still met)"
json -X PUT "$base/tables/$table/items/$key" -H 'content-type: application/json' -d "$v2"

step "3. start $victim with catch-up disabled"
start_replica "$victim" false
wait_for "$victim ready" replica_ready
echo "$victim holds: $(replica_item)"

step "4. set quorum W=2 R=1 (R+W<=N: weak, stale reads allowed)"
set_quorum 2 1
wait_for "all replicas alive" cluster_ready
stale=0
for i in $(seq "$reads_at_weak_quorum"); do
  value=$(get_value)
  echo "read $i at R=1: $value"
  [ "$value" = v1 ] && stale=$((stale + 1))
done
[ "$stale" -ge 1 ] || fail "no read returned v1 at R=1"
echo "stale reads: $stale of $reads_at_weak_quorum"

step "5. set quorum W=2 R=2"
set_quorum 2 2
wait_for "all replicas alive" cluster_ready
echo "read at R=2: $(get_value)"
[ "$(get_value)" = v2 ] || fail "R=2 read did not return v2"

step "6. read repair: $victim must hold the second write"
# Entry versions are log offsets, so "version 2" means the second write, compared against the leader's entry.
leader_version() { curl -s "$leader_url/internal/items/$table/$key" | jq -r .version; }
deadline=$((SECONDS + repair_timeout_s))
until [ "$(replica_item | jq -r '.version // empty')" = "$(leader_version)" ]; do
  [ "$SECONDS" -lt "$deadline" ] || fail "$victim still lacks the second write: $(replica_item)"
  get_value >/dev/null
  sleep 1
done
echo "version 2 on $victim (entry: $(replica_item | jq -c '{item, version}'))"

step "restore catch-up on $victim"
start_replica "$victim" true
echo "DEMO OK"
