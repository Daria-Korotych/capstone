#!/usr/bin/env bash
# Usage: smoke.sh <coordinator-url>. End-to-end check of a running cluster.
# Tokens: $KV_TOKEN (bench) and $KV_READ_TOKEN (read-only) when set, as in CI; otherwise issued here with the
# private key at $KV_JWT_KEY (default ~/.config/kv/jwt-ed25519.pem).
set -euo pipefail

for tool in curl jq; do
  command -v "$tool" >/dev/null || { echo "SMOKE FAILED: $tool is required but not installed" >&2; exit 1; }
done

base="${1:?usage: smoke.sh <coordinator-url>}"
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
token_ttl_s=3600
bench_scopes="read write admin"
all_tables="*"
metrics_url="$base/metrics"
requests_metric=kv_requests_total

fail() { echo "SMOKE FAILED: $*" >&2; exit 1; }
issue_token="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/m4/issue-token.sh"
token=${KV_TOKEN:-$("$issue_token" bench "$bench_scopes" "$all_tables" "$token_ttl_s")} || fail "cannot issue the bench token"
read_token=${KV_READ_TOKEN:-$("$issue_token" smoke-reader read "$all_tables" "$token_ttl_s")} || fail "cannot issue the read token"
code() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
status() { code -H "Authorization: Bearer $token" "$@"; }
kv() { curl -H "Authorization: Bearer $token" "$@"; }
# docker-compose.yml refuses to parse without KV_JWT_PUBLIC_KEY; ps/stop/start never use its value.
compose() { KV_JWT_PUBLIC_KEY=${KV_JWT_PUBLIC_KEY:-unused} docker compose "$@"; }

# The ring decides how many shards must be up: one right after an AWS deploy, two in docker compose.
deadline=$((SECONDS + wait_timeout_s))
until expected_shards=$(curl -sf "$base/health" | jq -e '.ring | length | select(. > 0)' 2>/dev/null); do
  [ "$SECONDS" -lt "$deadline" ] || fail "coordinator /health has no ring after ${wait_timeout_s}s"
  sleep "$poll_interval_s"
done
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
[ "$(kv -sf "$item_url" | jq -cS .)" = "$(jq -cS . <<<"$expected")" ] || fail "get does not match"
# bench has no delete scope (spec R7); the delete path itself is covered by pytest.
[ "$(status -X DELETE "$item_url")" = 403 ] || fail "delete with the bench token is not 403"
[ "$(status "$item_url")" = 200 ] || fail "item gone after a forbidden delete"
[ "$(code "$item_url")" = 401 ] || fail "get without a token is not 401"
[ "$(code -X PUT "$item_url" -H "Authorization: Bearer $read_token" -H 'content-type: application/json' -d "$body")" = 403 ] \
  || fail "put with a read-only token is not 403"

# Restart check needs a local compose stack; against a remote deployment it is skipped.
local_stack=false
case "$base" in
  http://localhost:*|http://127.0.0.1:*)
    command -v docker >/dev/null && compose ps --services 2>/dev/null | grep -qx "$restart_service" && local_stack=true
    ;;
esac
if [ "$local_stack" = true ]; then
  # Stop a follower, write a key it will miss (W=2 still met), start it: it must catch up from the leader's log.
  trap 'compose start "$restart_service" >/dev/null 2>&1 || true' EXIT
  compose stop "$restart_service" >/dev/null
  missed_key=""
  for i in $(seq "$max_key_probes"); do
    candidate="missed$i"
    kv -sf -X PUT "$base/tables/$table/items/$candidate" -H 'content-type: application/json' -d "$body" >/dev/null || fail "put while $restart_service is down"
    if curl -sf "$restart_leader_url/internal/items/$table/$candidate" >/dev/null; then missed_key=$candidate; break; fi
  done
  [ -n "$missed_key" ] || fail "no key landed on $restart_shard in $max_key_probes probes"
  compose start "$restart_service" >/dev/null
  trap - EXIT
  deadline=$((SECONDS + catchup_timeout_s))
  until [ "$(status "$restart_replica_url/internal/items/$table/$missed_key")" = 200 ]; do
    [ "$SECONDS" -lt "$deadline" ] || fail "$restart_service did not catch up on $missed_key within ${catchup_timeout_s}s of restart"
    sleep 1
  done
else
  echo "restart check skipped (not a local compose stack)"
fi
# Spec R10: /metrics is part of the smoke contract, served without a token.
curl -sf "$metrics_url" | grep -q "^$requests_metric" || fail "$metrics_url does not expose $requests_metric"
echo "SMOKE OK"
