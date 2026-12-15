#!/usr/bin/env bash
set -euo pipefail
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$DIR/env.sh"

[ $# -ge 2 ] && [ -n "$1" ] && [ -n "$2" ] || { echo "Usage: $0 <Owner> <ImageTag> [CiCidr]" >&2; exit 1; }
OWNER=$1
IMAGE_TAG=$2
CI_CIDR=${3:-}
STACK=kv-app
[ -n "${KV_JWT_PUBLIC_KEY:-}" ] || { echo "KV_JWT_PUBLIC_KEY is not set: use the line printed by scripts/m4/make-keys.sh" >&2; exit 1; }
"$DIR/check-session.sh" >/dev/null

if [ -z "${OPERATOR_CIDR:-}" ]; then
  IP=$(curl -sf --max-time 5 https://checkip.amazonaws.com | tr -d '[:space:]') || { echo "cannot detect operator IP; set OPERATOR_CIDR" >&2; exit 1; }
  OPERATOR_CIDR=$IP/32
fi
for cidr in "$OPERATOR_CIDR" "$CI_CIDR"; do
  case "$cidr" in */0) echo "refusing CIDR with /0 prefix: open to the world" >&2; exit 1;; esac
done

# A stack that failed on first create cannot be updated, only deleted.
STATUS=$(aws cloudformation describe-stacks --stack-name "$STACK" --region "$AWS_REGION" --query 'Stacks[0].StackStatus' --output text 2>/dev/null || true)
if [ "$STATUS" = ROLLBACK_COMPLETE ]; then
  aws cloudformation delete-stack --stack-name "$STACK" --region "$AWS_REGION"
  aws cloudformation wait stack-delete-complete --stack-name "$STACK" --region "$AWS_REGION"
fi

aws cloudformation deploy --region "$AWS_REGION" --stack-name "$STACK" \
  --template-file "$DIR/../infra/app.yaml" \
  --parameter-overrides ImageTag="$IMAGE_TAG" OperatorCidr="$OPERATOR_CIDR" CiCidr="$CI_CIDR" Owner="$OWNER" \
    JwtPublicKey="$KV_JWT_PUBLIC_KEY" \
  --tags Project=capstone-kv Milestone=m4 Owner="$OWNER" Environment=dev \
  --no-fail-on-empty-changeset

aws cloudformation describe-stacks --stack-name "$STACK" --region "$AWS_REGION" \
  --query "Stacks[0].Outputs[?OutputKey=='CoordinatorUrl'].OutputValue" --output text
