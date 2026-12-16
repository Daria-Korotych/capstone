#!/usr/bin/env bash
# Usage: verify-app.sh [ImageTag]. The tag defaults to $IMAGE_TAG (set by the deploy workflow).
set -euo pipefail
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$DIR/env.sh"

EXPECTED_VERSION=${1:-${IMAGE_TAG:-}}
[ -n "$EXPECTED_VERSION" ] || { echo "Usage: $0 <ImageTag> (or set IMAGE_TAG)" >&2; exit 1; }
"$DIR/check-session.sh" >/dev/null

STACK=kv-app
HEALTH_WAIT_S=90
SHARDS_WAIT_S=60
EXPECTED_REPLICAS=3
REPLICA_IDS="r1 r2 r3"
COORDINATOR_INSTANCES=1
FAILED=0

a() { aws "$@" --region "$AWS_REGION" 2>/dev/null || true; }
report() { if [ "$2" = 0 ]; then echo "PASS $1"; else echo "FAIL $1"; FAILED=1; fi; }
check() { local name=$1; shift; if "$@" >/dev/null 2>&1; then report "$name" 0; else report "$name" 1; fi; }
wait_for() { # seconds, command...
  local deadline=$((SECONDS + $1)); shift
  until "$@" >/dev/null 2>&1; do [ "$SECONDS" -lt "$deadline" ] || return 1; sleep 3; done
}

STATUS=$(a cloudformation describe-stacks --stack-name $STACK --query 'Stacks[0].StackStatus' --output text)
check "stack complete" test "$STATUS" = CREATE_COMPLETE -o "$STATUS" = UPDATE_COMPLETE

URL=$(a cloudformation describe-stacks --stack-name $STACK --query "Stacks[0].Outputs[?OutputKey=='CoordinatorUrl'].OutputValue" --output text)

check "coordinator /health (<=${HEALTH_WAIT_S}s)" wait_for $HEALTH_WAIT_S curl -sf --max-time 3 "$URL/health"
# The coordinator's ring is the source of truth: right after a deploy it is shard-1 only and shard-2 has no instances.
RING=$(curl -sf --max-time 3 "$URL/health" | jq -c '.ring // []' || echo '[]')
RING_SIZE=$(jq length <<< "$RING")
check "ring is not empty" test "$RING_SIZE" -gt 0
check "coordinator version is $EXPECTED_VERSION" test "$(curl -sf --max-time 3 "$URL/version" | jq -r .version)" = "$EXPECTED_VERSION"

EXPECTED_INSTANCES=$((COORDINATOR_INSTANCES + EXPECTED_REPLICAS * RING_SIZE))
# By Name, not stack tag: ASG instances carry the ASG's tags; a shard-2 instance outside the ring is counted and fails the check.
RUNNING=$(a ec2 describe-instances --filters 'Name=tag:Name,Values=kv-dev-coordinator,kv-dev-shard-*' Name=tag:Project,Values=capstone-kv Name=instance-state-name,Values=running --query 'Reservations[].Instances[].InstanceId' --output text | wc -w | tr -d ' ')
check "$EXPECTED_INSTANCES running instances" test "$RUNNING" = "$EXPECTED_INSTANCES"

SHARD_SG=$(a ec2 describe-security-groups --filters Name=tag:Name,Values=kv-dev-shard-sg Name=tag:Project,Values=capstone-kv --query 'SecurityGroups[0].GroupId' --output text)
OPEN=$(a ec2 describe-security-groups --group-ids "$SHARD_SG" --query "SecurityGroups[0].IpPermissions[].IpRanges[?CidrIp=='0.0.0.0/0'][]" --output text)
check "shard sg has no 0.0.0.0/0 ingress" test -n "$SHARD_SG" -a "$SHARD_SG" != None -a -z "$OPEN"

CURL_TIMEOUT_RC=28
for shard in $(jq -r '.[]' <<< "$RING"); do
  for replica_id in $REPLICA_IDS; do
    replica=$shard-$replica_id
    SHARD_IP=$(a ec2 describe-instances --filters Name=tag:Name,Values=kv-dev-$replica Name=tag:Project,Values=capstone-kv Name=instance-state-name,Values=running --query 'Reservations[0].Instances[0].PublicIpAddress' --output text)
    RC=x
    if [ -n "$SHARD_IP" ] && [ "$SHARD_IP" != None ]; then curl -s --max-time 3 -o /dev/null "http://$SHARD_IP:8081/health" && RC=0 || RC=$?; fi
    check "$replica 8081 times out from outside" test "$RC" = "$CURL_TIMEOUT_RC"
  done
done

ring_alive=". as \$views | all(\$ring[]; . as \$s | any(\$views[]; .shard_id == \$s and (.replicas | length) == $EXPECTED_REPLICAS and all(.replicas[]; .alive)))"
replicas_alive() { curl -sf --max-time 3 "$URL/shards" | jq -e --argjson ring "$RING" "$ring_alive"; }
check "/shards: every ring shard has $EXPECTED_REPLICAS alive replicas (<=${SHARDS_WAIT_S}s)" wait_for $SHARDS_WAIT_S replicas_alive
# 8081 is closed from here: each replica's version comes from its heartbeat, via the coordinator's /shards.
ring_versions='. as $views | all($ring[]; . as $s | all($views[] | select(.shard_id == $s) | .replicas[]; .version == $version))'
replicas_versioned() { curl -sf --max-time 3 "$URL/shards" | jq -e --argjson ring "$RING" --arg version "$EXPECTED_VERSION" "$ring_versions"; }
check "every ring replica reports version $EXPECTED_VERSION" replicas_versioned
check "smoke" "$DIR/smoke.sh" "$URL"

exit $FAILED
