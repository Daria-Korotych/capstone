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

outputs() { aws cloudformation describe-stacks --stack-name "$STACK" --region "$AWS_REGION" --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }

# 9-instance cap (spec R3): CloudFormation starts replacements before it deletes the old instances,
# which fits only with the bench client gone and shard-2 at 0 (5 instances + 4 replacements).
if aws cloudformation describe-stacks --stack-name "$BENCH_STACK" --region "$AWS_REGION" >/dev/null 2>&1; then
  echo "stack $BENCH_STACK exists: delete it before deploying $STACK" >&2; exit 1
fi

# A stack that failed on first create cannot be updated, only deleted.
STATUS=$(aws cloudformation describe-stacks --stack-name "$STACK" --region "$AWS_REGION" --query 'Stacks[0].StackStatus' --output text 2>/dev/null || true)
if [ "$STATUS" = ROLLBACK_COMPLETE ]; then
  aws cloudformation delete-stack --stack-name "$STACK" --region "$AWS_REGION"
  aws cloudformation wait stack-delete-complete --stack-name "$STACK" --region "$AWS_REGION"
elif [ -n "$STATUS" ]; then
  # A pre-ASG stack still runs shard-2 as EC2, which CloudFormation would delete only after the replacements are up.
  case "$(outputs Shard2AsgNames)" in ''|None) echo "stack $STACK has no shard-2 ASGs: delete it before the first ASG deploy" >&2; exit 1;; esac
  "$DIR/m5/shard2.sh" down >&2
fi

aws cloudformation deploy --region "$AWS_REGION" --stack-name "$STACK" \
  --template-file "$DIR/../infra/app.yaml" \
  --parameter-overrides ImageTag="$IMAGE_TAG" OperatorCidr="$OPERATOR_CIDR" CiCidr="$CI_CIDR" Owner="$OWNER" \
    JwtPublicKey="$KV_JWT_PUBLIC_KEY" \
  --tags Project=capstone-kv Milestone=m5 Owner="$OWNER" Environment=dev \
  --no-fail-on-empty-changeset

# Not settable as a template property: ReplaceUnhealthy would refill a dead leader with an empty instance tagged leader.
IFS=, read -r -a ASGS <<< "$(outputs Shard2AsgNames)"
for asg in "${ASGS[@]}"; do
  aws autoscaling suspend-processes --region "$AWS_REGION" --auto-scaling-group-name "$asg" --scaling-processes ReplaceUnhealthy AZRebalance
done

outputs CoordinatorUrl
