#!/usr/bin/env bash
# Usage: demo-failover.sh [compose | aws <Owner>]. Spec R6: a follower misses a write, R=1 reads it stale, R=2 repairs it.
# Signs a bench token with the private key at $KV_JWT_KEY (default ~/.config/kv/jwt-ed25519.pem).
set -euo pipefail

usage() { echo "usage: demo-failover.sh [compose | aws <Owner>]" >&2; exit 2; }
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
victim=shard-1-r3
max_key_probes=40
settle_reads=6
ready_timeout_s=40
repair_timeout_s=10
reads_at_weak_quorum=3
table="demo_$(date +%s)"
key=""
v1='{"v":"v1"}'
v2='{"v":"v2"}'
token_ttl_s=3600
bench_scopes="read write admin"
all_tables="*"

step() { printf '\n== %s\n' "$*"; }
fail() { echo "DEMO FAILED: $*" >&2; exit 1; }
token=$("$dir/../m4/issue-token.sh" bench "$bench_scopes" "$all_tables" "$token_ttl_s") || fail "cannot issue the bench token"
kv() { curl -H "Authorization: Bearer $token" "$@"; }
json() { kv -s -w ' [HTTP %{http_code}]\n' "$@"; }
wait_for() { # <description> <command...>
  local what=$1; shift
  local deadline=$((SECONDS + ready_timeout_s))
  until "$@" >/dev/null 2>&1; do
    [ "$SECONDS" -lt "$deadline" ] || fail "timeout waiting for $what"
    sleep 1
  done
}

# --- mode adapters: the only code that differs between compose and aws ---
# replica_get/replica_has take <leader|victim> <path>: the shard-1 leader (r1) or the demo victim (r3).
if [ "$mode" = compose ]; then
  # Recreating the coordinator re-reads docker-compose.yml, which needs the real key.
  [ -n "${KV_JWT_PUBLIC_KEY:-}" ] || fail "set KV_JWT_PUBLIC_KEY (the value the stack was started with)"
  base=http://localhost:8080
  replica_url() { if [ "$1" = leader ]; then echo http://localhost:8091; else echo http://localhost:8093; fi; }
  stop_replica() { docker compose stop "$1" >/dev/null; }
  start_replica() { # <service> <catchup true|false>
    KV_R3_CATCHUP=$2 docker compose up -d --no-deps "$1" >/dev/null
  }
  set_quorum() { # <W> <R>
    KV_W=$1 KV_R=$2 docker compose up -d --no-deps --force-recreate coordinator >/dev/null
  }
  replica_get() { curl -s "$(replica_url "$1")$2"; }
  replica_has() { curl -sf "$(replica_url "$1")$2" >/dev/null; }
  close_mode() { :; }
else
  source "$dir/../env.sh"
  "$dir/../check-session.sh" >/dev/null
  source "$dir/ec2-ssh.sh"
  base=$(aws cloudformation describe-stacks --stack-name kv-app --region "$AWS_REGION" \
    --query "Stacks[0].Outputs[?OutputKey=='CoordinatorUrl'].OutputValue" --output text)
  # Replica ports are private: internal reads run on the replica host itself.
  replica_host() { if [ "$1" = leader ]; then echo kv-dev-shard-1-r1; else echo "kv-dev-$victim"; fi; }
  stop_replica() { ec2_ssh "kv-dev-$1" sudo docker stop kv >/dev/null; }
  start_replica() { # <replica> <catchup true|false>
    ec2_ssh "kv-dev-$1" "sudo sed -i 's/^KV_CATCHUP=.*/KV_CATCHUP=$2/' /etc/kv.env && sudo /usr/local/bin/kv-run" >/dev/null
  }
  set_quorum() { "$dir/set-quorum.sh" "$owner" "$1" "$2" >/dev/null; }
  replica_get() { ec2_ssh "$(replica_host "$1")" "curl -s http://localhost:8081$2"; }
  replica_has() { ec2_ssh "$(replica_host "$1")" "curl -sf -o /dev/null http://localhost:8081$2"; }
  close_mode() { ec2_ssh_close; }
fi
replica_item() { replica_get victim "/internal/items/$table/$key"; }
leader_has() { replica_has leader "/internal/items/$table/$1"; }
replica_has_key() { replica_has victim "/internal/items/$table/$key"; }
replica_ready() { [ "$(replica_get victim /health | jq -r .ready)" = true ]; }
cluster_ready() {
  curl -sf "$base/shards" | jq -e 'length == 2 and all(.[]; (.replicas | length) == 3 and all(.replicas[]; .alive))'
}
# --- end adapters ---

# On any failure leave the cluster as the smoke test expects it: r3 catching up, quorum 2/2.
cleanup() {
  status=$?
  if [ "$status" -ne 0 ]; then
    echo "restoring $victim (catch-up on) and quorum 2/2" >&2
    start_replica "$victim" true || true
    set_quorum 2 2 || true
  fi
  close_mode
}
trap cleanup EXIT

entry_version() { replica_get "$1" "/internal/items/$table/$key" | jq -r '.version // "none"'; }
show_versions() { echo "entry version: leader $(entry_version leader), $victim $(entry_version victim)"; }
get_value() { kv -s "$base/tables/$table/items/$key" | jq -r '.v // "none"'; }

step "0. cluster at W=2 R=2"
set_quorum 2 2
wait_for "all replicas alive" cluster_ready
json -X POST "$base/tables" -H 'content-type: application/json' -d "$(jq -cn --arg n "$table" '{name: $n, partition_key: "id"}')"
# The demo replica set is shard-1's: probe for a key that hashes to it.
for i in $(seq "$max_key_probes"); do
  candidate="k$i"
  wait_for "PUT $candidate" kv -sf -X PUT "$base/tables/$table/items/$candidate" -H 'content-type: application/json' -d "$v1"
  if leader_has "$candidate"; then key=$candidate; break; fi
done
[ -n "$key" ] || fail "no key landed on shard-1 in $max_key_probes probes"
json -X PUT "$base/tables/$table/items/$key" -H 'content-type: application/json' -d "$v1"
# W=2 acks before the third replica necessarily has v1; the demo needs it there before the stop.
wait_for "$victim to hold v1" replica_has_key
echo "key $key lives on shard-1; GET: $(get_value)"
show_versions

step "1. stop $victim"
stop_replica "$victim"

step "2. PUT v2 while $victim is down (W=2 still met)"
json -X PUT "$base/tables/$table/items/$key" -H 'content-type: application/json' -d "$v2"

step "3. start $victim with catch-up disabled"
start_replica "$victim" false
wait_for "$victim ready" replica_ready
echo "$victim holds: $(replica_item | jq -c '{item, version}')"
show_versions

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
leader_version() { replica_get leader "/internal/items/$table/$key" | jq -r .version; }
deadline=$((SECONDS + repair_timeout_s))
until [ "$(replica_item | jq -r '.version // empty')" = "$(leader_version)" ]; do
  [ "$SECONDS" -lt "$deadline" ] || fail "$victim still lacks the second write: $(replica_item)"
  get_value >/dev/null
  sleep 1
done
echo "second write (v2) on $victim: entry version $(entry_version victim) == leader's $(entry_version leader)"

step "restore catch-up on $victim"
start_replica "$victim" true
# Until the coordinator's view of the restarted replica settles, reads can answer 503; leave a calm cluster behind.
stable_reads() {
  for _ in $(seq "$settle_reads"); do [ "$(kv -s -o /dev/null -w '%{http_code}' "$base/tables/$table/items/$key")" = 200 ] || return 1; done
}
wait_for "$victim ready" replica_ready
wait_for "reads to settle" stable_reads
echo "DEMO OK"
