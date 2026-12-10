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
restart_replica=r2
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
[ "$(status -X PUT "$item_url" -H 'content-type: application/json' -d "$body")" = 201 ] || fail "put"
[ "$(status -I "$item_url")" = 200 ] || fail "head after put"
[ "$(curl -sf "$item_url" | jq -cS .)" = "$(jq -cS . <<<"$expected")" ] || fail "get does not match"
[ "$(status -X DELETE "$item_url")" = 204 ] || fail "delete"
[ "$(status "$item_url")" = 404 ] || fail "get after delete is not 404"

# Restart check needs a local compose stack; against a remote deployment it is skipped.
case "$base" in
  http://localhost:*|http://127.0.0.1:*)
    if command -v docker >/dev/null && docker compose ps --services 2>/dev/null | grep -qx "$restart_service"; then
      docker compose restart "$restart_service" >/dev/null
      # Offsets as seen by the coordinator: the restarted follower must reach its leader's.
      offsets_equal=".[] | select(.shard_id == \"$restart_shard\") | .replicas
        | ([.[] | select(.role == \"leader\") | .last_offset][0]) as \$lead
        | .[] | select(.replica_id == \"$restart_replica\" and .alive and .last_offset == \$lead)"
      deadline=$((SECONDS + catchup_timeout_s + poll_interval_s))
      until curl -sf "$base/shards" | jq -e "$offsets_equal" >/dev/null 2>&1; do
        [ "$SECONDS" -lt "$deadline" ] || fail "$restart_service did not reach the leader's last_offset within ${catchup_timeout_s}s of restart"
        sleep 1
      done
    fi
    ;;
esac
echo "SMOKE OK"
