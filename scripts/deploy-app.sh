#!/usr/bin/env bash
set -euo pipefail
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$DIR/env.sh"

[ $# -ge 2 ] && [ -n "$1" ] && [ -n "$2" ] || { echo "Usage: $0 <Owner> <ImageTag> [CiCidr]" >&2; exit 1; }
OWNER=$1
IMAGE_TAG=$2
CI_CIDR=${3:-}
STACK=kv-app
BENCH_STACK=kv-bench
[ -n "${KV_JWT_PUBLIC_KEY:-}" ] || { echo "KV_JWT_PUBLIC_KEY is not set: use the line printed by scripts/m4/make-keys.sh" >&2; exit 1; }
"$DIR/check-session.sh" >/dev/null

if [ -z "${OPERATOR_CIDR:-}" ]; then
  IP=$(curl -sf --max-time 5 https://checkip.amazonaws.com | tr -d '[:space:]') || { echo "cannot detect operator IP; set OPERATOR_CIDR" >&2; exit 1; }
  OPERATOR_CIDR=$IP/32
fi
for cidr in "$OPERATOR_CIDR" "$CI_CIDR"; do
  case "$cidr" in */0) echo "refusing CIDR with /0 prefix: open to the world" >&2; exit 1;; esac
done

SHARD2_ASGS=3
INITIAL_RING='["shard-1"]'
DRAIN="python -m kv.autoscaler --do scale_down"
HEALTH_TIMEOUT_S=5

outputs() { aws cloudformation describe-stacks --stack-name "$STACK" --region "$AWS_REGION" --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
# Status of a stack, empty if it does not exist; any other error (expired session, throttling) aborts.
stack_status() {
  local out
  if out=$(aws cloudformation describe-stacks --stack-name "$1" --region "$AWS_REGION" --query 'Stacks[0].StackStatus' --output text 2>&1); then
    echo "$out"
  elif [[ "$out" == *"does not exist"* ]]; then
    echo ""
  else
    echo "describe-stacks $1 failed: $out" >&2; return 1
  fi
}
asg_names() {
  IFS=, read -r -a ASGS <<< "$(outputs Shard2AsgNames)"
  [ "${#ASGS[@]}" = "$SHARD2_ASGS" ] || { echo "stack $STACK must output $SHARD2_ASGS Shard2AsgNames, got '${ASGS[*]}': delete it before the first ASG deploy" >&2; exit 1; }
}

# 9-instance cap (spec R3): CloudFormation starts replacements before it deletes the old instances,
# which fits only with the bench client gone and shard-2 at 0 (5 instances + 4 replacements).
BENCH_STATUS=$(stack_status "$BENCH_STACK")
[ -z "$BENCH_STATUS" ] || { echo "stack $BENCH_STACK exists ($BENCH_STATUS): delete it before deploying $STACK" >&2; exit 1; }

# A stack that failed on first create cannot be updated, only deleted.
STATUS=$(stack_status "$STACK")
if [ "$STATUS" = ROLLBACK_COMPLETE ]; then
  aws cloudformation delete-stack --stack-name "$STACK" --region "$AWS_REGION"
  aws cloudformation wait stack-delete-complete --stack-name "$STACK" --region "$AWS_REGION"
elif [ -n "$STATUS" ]; then
  # A pre-ASG stack still runs shard-2 as EC2, which CloudFormation would delete only after the replacements are up.
  asg_names
  # Scaling shard-2 to 0 before its keys are migrated back would drop them. The ring is ["shard-1"] from the first moment of a drain, so the migration must be idle too.
  HEALTH=$(curl -sf --max-time "$HEALTH_TIMEOUT_S" "$(outputs CoordinatorUrl)/health" | jq -r '"\(.migration) \(.ring | tojson)"') || HEALTH=""
  read -r MIGRATION RING <<< "$HEALTH" || true
  if [ -z "$RING" ]; then
    [ "${FORCE_RESET:-0}" = 1 ] || { echo "cannot read the ring from the coordinator: set FORCE_RESET=1 to deploy anyway (shard-2 keys are lost)" >&2; exit 1; }
  elif [ "$MIGRATION" = running ]; then
    echo "ring is $RING and its migration is running: wait until /health shows migration idle, then retry" >&2; exit 1
  elif [ "$MIGRATION" = null ]; then
    echo "coordinator /health has no migration state (image older than this script): run $DRAIN, then delete the stacks kv-monitoring and $STACK once" >&2; exit 1
  elif [ "$RING" != "$INITIAL_RING" ] || [ "$MIGRATION" != idle ]; then
    echo "ring is $RING, migration $MIGRATION: need $INITIAL_RING and idle: drain first: $DRAIN (if it fails: docs/m5/runbook.md, Stuck migration)" >&2; exit 1
  fi
  "$DIR/m5/shard2.sh" down >&2
fi

aws cloudformation deploy --region "$AWS_REGION" --stack-name "$STACK" \
  --template-file "$DIR/../infra/app.yaml" \
  --parameter-overrides ImageTag="$IMAGE_TAG" OperatorCidr="$OPERATOR_CIDR" CiCidr="$CI_CIDR" Owner="$OWNER" \
    JwtPublicKey="$KV_JWT_PUBLIC_KEY" \
  --tags Project=capstone-kv Milestone=m5 Owner="$OWNER" Environment=dev \
  --no-fail-on-empty-changeset

# Not settable as a template property: ReplaceUnhealthy would refill a dead leader with an empty instance tagged leader.
asg_names
for asg in "${ASGS[@]}"; do
  aws autoscaling suspend-processes --region "$AWS_REGION" --auto-scaling-group-name "$asg" --scaling-processes ReplaceUnhealthy AZRebalance
done

outputs CoordinatorUrl
