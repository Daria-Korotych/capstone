#!/usr/bin/env bash
# Usage: deploy-monitoring.sh <Owner> [ImageTag]. ImageTag defaults to the one kv-app runs. Prints GrafanaUrl.
set -euo pipefail
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$DIR/env.sh"

[ $# -ge 1 ] && [ -n "$1" ] || { echo "Usage: $0 <Owner> [ImageTag]" >&2; exit 1; }
OWNER=$1
IMAGE_TAG=${2:-}
STACK=kv-monitoring
APP_STACK=kv-app
"$DIR/check-session.sh" >/dev/null

app() { aws cloudformation describe-stacks --stack-name "$APP_STACK" --region "$AWS_REGION" --query "$1" --output text; }
[ -n "$IMAGE_TAG" ] || IMAGE_TAG=$(app "Stacks[0].Parameters[?ParameterKey=='ImageTag'].ParameterValue")
COORDINATOR_IP=$(app "Stacks[0].Outputs[?OutputKey=='CoordinatorPrivateIp'].OutputValue")

if [ -z "${OPERATOR_CIDR:-}" ]; then
  IP=$(curl -sf --max-time 5 https://checkip.amazonaws.com | tr -d '[:space:]') || { echo "cannot detect operator IP; set OPERATOR_CIDR" >&2; exit 1; }
  OPERATOR_CIDR=$IP/32
fi
case "$OPERATOR_CIDR" in */0) echo "refusing CIDR with /0 prefix: open to the world" >&2; exit 1;; esac

# A stack that failed on first create cannot be updated, only deleted.
STATUS=$(aws cloudformation describe-stacks --stack-name "$STACK" --region "$AWS_REGION" --query 'Stacks[0].StackStatus' --output text 2>/dev/null || true)
if [ "$STATUS" = ROLLBACK_COMPLETE ]; then
  aws cloudformation delete-stack --stack-name "$STACK" --region "$AWS_REGION"
  aws cloudformation wait stack-delete-complete --stack-name "$STACK" --region "$AWS_REGION"
fi

aws cloudformation deploy --region "$AWS_REGION" --stack-name "$STACK" \
  --template-file "$DIR/../infra/monitoring.yaml" \
  --parameter-overrides ImageTag="$IMAGE_TAG" OperatorCidr="$OPERATOR_CIDR" Owner="$OWNER" \
    CoordinatorPrivateIp="$COORDINATOR_IP" \
  --tags Project=capstone-kv Milestone=m4 Owner="$OWNER" Environment=dev \
  --no-fail-on-empty-changeset

aws cloudformation describe-stacks --stack-name "$STACK" --region "$AWS_REGION" \
  --query "Stacks[0].Outputs[?OutputKey=='GrafanaUrl'].OutputValue" --output text
