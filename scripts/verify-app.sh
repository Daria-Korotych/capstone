#!/usr/bin/env bash
set -euo pipefail
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$DIR/env.sh"
"$DIR/check-session.sh" >/dev/null

STACK=kv-app
HEALTH_WAIT_S=90
SHARDS_WAIT_S=60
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

RUNNING=$(a ec2 describe-instances --filters Name=tag:Project,Values=capstone-kv Name=tag:Milestone,Values=m2 Name=instance-state-name,Values=running --query 'Reservations[].Instances[].InstanceId' --output text | wc -w | tr -d ' ')
check "3 running instances" test "$RUNNING" = 3

SHARD_SG=$(a ec2 describe-security-groups --filters Name=tag:Name,Values=kv-dev-shard-sg Name=tag:Milestone,Values=m2 --query 'SecurityGroups[0].GroupId' --output text)
OPEN=$(a ec2 describe-security-groups --group-ids "$SHARD_SG" --query "SecurityGroups[0].IpPermissions[].IpRanges[?CidrIp=='0.0.0.0/0'][]" --output text)
check "shard sg has no 0.0.0.0/0 ingress" test -n "$SHARD_SG" -a "$SHARD_SG" != None -a -z "$OPEN"

CURL_TIMEOUT_RC=28
for n in 1 2; do
  SHARD_IP=$(a ec2 describe-instances --filters Name=tag:Name,Values=kv-dev-shard-$n Name=instance-state-name,Values=running --query 'Reservations[0].Instances[0].PublicIpAddress' --output text)
  RC=x
  if [ -n "$SHARD_IP" ] && [ "$SHARD_IP" != None ]; then curl -s --max-time 3 -o /dev/null "http://$SHARD_IP:8081/health" && RC=0 || RC=$?; fi
  check "shard-$n 8081 times out from outside" test "$RC" = "$CURL_TIMEOUT_RC"
done

check "coordinator /health (<=${HEALTH_WAIT_S}s)" wait_for $HEALTH_WAIT_S curl -sf --max-time 3 "$URL/health"
shards_two() { [ "$(curl -sf --max-time 3 "$URL/shards" | jq length)" = 2 ]; }
check "/shards lists 2 (<=${SHARDS_WAIT_S}s)" wait_for $SHARDS_WAIT_S shards_two
check "smoke" "$DIR/smoke.sh" "$URL"

exit $FAILED
