#!/usr/bin/env bash
# Push the live sandbox session credentials and operator IP to GitHub secrets for the deploy workflow.
set -euo pipefail
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$DIR/env.sh"
REPO=Daria-Korotych/capstone

# The session must be the one in ~/.aws/credentials [default], not an inherited env override.
unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN
AWS_PROFILE=default "$DIR/check-session.sh" >/dev/null

for name in aws_access_key_id aws_secret_access_key aws_session_token; do
  value=$(aws configure get "$name" --profile default || true)
  [ -n "$value" ] || { echo "$name missing in [default] of ~/.aws/credentials" >&2; exit 1; }
  secret=$(printf %s "$name" | tr '[:lower:]' '[:upper:]')
  printf %s "$value" | gh secret set "$secret" --repo "$REPO" >/dev/null
  echo "set secret $secret"
done

IP=$(curl -sf --max-time 5 https://checkip.amazonaws.com | tr -d '[:space:]' || true)
[ -n "$IP" ] || { echo "cannot detect operator IP" >&2; exit 1; }
printf %s "$IP/32" | gh secret set OPERATOR_CIDR --repo "$REPO" >/dev/null
echo "set secret OPERATOR_CIDR"
