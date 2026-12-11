#!/usr/bin/env bash
# Usage: smoke.sh <coordinator-url>. End-to-end check of a running cluster.
set -euo pipefail

for tool in curl jq; do
  command -v "$tool" >/dev/null || { echo "SMOKE FAILED: $tool is required but not installed" >&2; exit 1; }
done

base="${1:?usage: smoke.sh <coordinator-url>}"
expected_shards=2
expected_replicas=3
restart_service=shard-1-r2
restart_shard=shard-1
restart_leader_url=http://localhost:8091
restart_replica_url=http://localhost:8092
max_key_probes=40
catchup_timeout_s=10
wait_timeout_s=40
poll_interval_s=2
table="smoke_$(date +%s)_$$"
item_url="$base/tables/$table/items/k1"
body='{"v":"hello"}'
expected='{"v":"hello","id":"k1"}'

fail() { echo "SMOKE FAILED: $*" >&2; exit 1; }
status() { curl -s -o /dev/null -w '%{http_code}' "$@"; }

deadline=$((SECONDS + wait_timeout_s))
until [ "$(curl -sf "$base/shards" | jq length 2>/dev/null || true)" = "$expected_shards" ]; do
  [ "$SECONDS" -lt "$deadline" ] || fail "fewer than $expected_shards shards registered after ${wait_timeout_s}s"
  sleep "$poll_interval_s"
done

# Every replica must be registered and alive, not just the shards.
all_alive='all(.[]; (.replicas | length) == '"$expected_replicas"' and all(.replicas[]; .alive))'
deadline=$((SECONDS + wait_timeout_s))
until curl -sf "$base/shards" | jq -e "$all_alive" >/dev/null 2>&1; do
  [ "$SECONDS" -lt "$deadline" ] || fail "not all $expected_replicas replicas of every shard are alive after ${wait_timeout_s}s"
  sleep "$poll_interval_s"
done

table_def=$(jq -cn --arg name "$table" '{name: $name, partition_key: "id"}')
[ "$(status -X POST "$base/tables" -H 'content-type: application/json' -d "$table_def")" = 201 ] || fail "create table"
# A fresh leader answers 503 leader_recovering until its next heartbeat tick.
deadline=$((SECONDS + wait_timeout_s))
until [ "$(status -X PUT "$item_url" -H 'content-type: application/json' -d "$body")" = 201 ]; do
  [ "$SECONDS" -lt "$deadline" ] || fail "put did not return 201 within ${wait_timeout_s}s"
  sleep "$poll_interval_s"
done
[ "$(status -I "$item_url")" = 200 ] || fail "head after put"
[ "$(curl -sf "$item_url" | jq -cS .)" = "$(jq -cS . <<<"$expected")" ] || fail "get does not match"
[ "$(status -X DELETE "$item_url")" = 204 ] || fail "delete"
[ "$(status "$item_url")" = 404 ] || fail "get after delete is not 404"

# Restart check needs a local compose stack; against a remote deployment it is skipped.
local_stack=false
case "$base" in
  http://localhost:*|http://127.0.0.1:*)
    command -v docker >/dev/null && docker compose ps --services 2>/dev/null | grep -qx "$restart_service" && local_stack=true
    ;;
esac
if [ "$local_stack" = true ]; then
  # Stop a follower, write a key it will miss (W=2 still met), start it: it must catch up from the leader's log.
  trap 'docker compose start "$restart_service" >/dev/null 2>&1 || true' EXIT
  docker compose stop "$restart_service" >/dev/null
  missed_key=""
  for i in $(seq "$max_key_probes"); do
    candidate="missed$i"
    curl -sf -X PUT "$base/tables/$table/items/$candidate" -H 'content-type: application/json' -d "$body" >/dev/null || fail "put while $restart_service is down"
    if curl -sf "$restart_leader_url/internal/items/$table/$candidate" >/dev/null; then missed_key=$candidate; break; fi
  done
  [ -n "$missed_key" ] || fail "no key landed on $restart_shard in $max_key_probes probes"
  docker compose start "$restart_service" >/dev/null
  trap - EXIT
  deadline=$((SECONDS + catchup_timeout_s))
  until [ "$(status "$restart_replica_url/internal/items/$table/$missed_key")" = 200 ]; do
    [ "$SECONDS" -lt "$deadline" ] || fail "$restart_service did not catch up on $missed_key within ${catchup_timeout_s}s of restart"
    sleep 1
  done
else
  echo "restart check skipped (not a local compose stack)"
fi
echo "SMOKE OK"
