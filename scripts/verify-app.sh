#!/usr/bin/env bash
set -euo pipefail
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$DIR/env.sh"
"$DIR/check-session.sh" >/dev/null

STACK=kv-app
HEALTH_WAIT_S=90
SHARDS_WAIT_S=60
EXPECTED_INSTANCES=7
EXPECTED_SHARDS=2
EXPECTED_REPLICAS=3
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

RUNNING=$(a ec2 describe-instances --filters Name=tag:aws:cloudformation:stack-name,Values=$STACK Name=instance-state-name,Values=running --query 'Reservations[].Instances[].InstanceId' --output text | wc -w | tr -d ' ')
check "$EXPECTED_INSTANCES running instances" test "$RUNNING" = "$EXPECTED_INSTANCES"

SHARD_SG=$(a ec2 describe-security-groups --filters Name=tag:Name,Values=kv-dev-shard-sg Name=tag:Project,Values=capstone-kv --query 'SecurityGroups[0].GroupId' --output text)
OPEN=$(a ec2 describe-security-groups --group-ids "$SHARD_SG" --query "SecurityGroups[0].IpPermissions[].IpRanges[?CidrIp=='0.0.0.0/0'][]" --output text)
check "shard sg has no 0.0.0.0/0 ingress" test -n "$SHARD_SG" -a "$SHARD_SG" != None -a -z "$OPEN"

CURL_TIMEOUT_RC=28
for replica in shard-1-r1 shard-1-r2 shard-1-r3 shard-2-r1 shard-2-r2 shard-2-r3; do
  SHARD_IP=$(a ec2 describe-instances --filters Name=tag:Name,Values=kv-dev-$replica Name=tag:Project,Values=capstone-kv Name=instance-state-name,Values=running --query 'Reservations[0].Instances[0].PublicIpAddress' --output text)
  RC=x
  if [ -n "$SHARD_IP" ] && [ "$SHARD_IP" != None ]; then curl -s --max-time 3 -o /dev/null "http://$SHARD_IP:8081/health" && RC=0 || RC=$?; fi
  check "$replica 8081 times out from outside" test "$RC" = "$CURL_TIMEOUT_RC"
done

check "coordinator /health (<=${HEALTH_WAIT_S}s)" wait_for $HEALTH_WAIT_S curl -sf --max-time 3 "$URL/health"
all_alive="length == $EXPECTED_SHARDS and all(.[]; (.replicas | length) == $EXPECTED_REPLICAS and all(.replicas[]; .alive))"
replicas_alive() { curl -sf --max-time 3 "$URL/shards" | jq -e "$all_alive"; }
check "/shards lists $EXPECTED_SHARDS shards x $EXPECTED_REPLICAS alive replicas (<=${SHARDS_WAIT_S}s)" wait_for $SHARDS_WAIT_S replicas_alive
check "smoke" "$DIR/smoke.sh" "$URL"

exit $FAILED
