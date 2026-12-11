#!/usr/bin/env bash
# Usage: set-quorum.sh <Owner> <W> <R>. Restarts only the coordinator container of kv-app with new KV_W/KV_R (spec R10).
set -euo pipefail
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$DIR/../env.sh"

[ $# -eq 3 ] || { echo "Usage: $0 <Owner> <W> <R>" >&2; exit 1; }
OWNER=$1 W=$2 R=$3
N=3
STACK=kv-app
COORDINATOR=kv-dev-coordinator
EXPECTED_SHARDS=2
READY_TIMEOUT_S=60
POLL_INTERVAL_S=2
for v in "$W" "$R"; do
  [[ "$v" =~ ^[1-9]$ ]] && [ "$v" -le "$N" ] || { echo "W and R must be 1..$N, got W=$W R=$R" >&2; exit 1; }
done
"$DIR/../check-session.sh" >/dev/null

source "$DIR/ec2-ssh.sh"
trap ec2_ssh_close EXIT

OWNER_TAG=$(aws ec2 describe-instances --region "$AWS_REGION" \
  --filters "Name=tag:Name,Values=$COORDINATOR" Name=tag:Project,Values=capstone-kv Name=instance-state-name,Values=running \
  --query "Reservations[0].Instances[0].Tags[?Key=='Owner'].Value | [0]" --output text)
[ "$OWNER_TAG" = "$OWNER" ] || { echo "$COORDINATOR owner is '$OWNER_TAG', not '$OWNER'" >&2; exit 1; }

URL=$(aws cloudformation describe-stacks --stack-name "$STACK" --region "$AWS_REGION" \
  --query "Stacks[0].Outputs[?OutputKey=='CoordinatorUrl'].OutputValue" --output text)

ec2_ssh "$COORDINATOR" "sudo sed -i -e 's/^KV_W=.*/KV_W=$W/' -e 's/^KV_R=.*/KV_R=$R/' /etc/kv.env && sudo /usr/local/bin/kv-run" >/dev/null

all_alive="length == $EXPECTED_SHARDS and all(.[]; (.replicas | length) == $N and all(.replicas[]; .alive))"
deadline=$((SECONDS + READY_TIMEOUT_S))
until curl -sf --max-time 3 "$URL/shards" | jq -e "$all_alive" >/dev/null 2>&1; do
  [ "$SECONDS" -lt "$deadline" ] || { echo "not all replicas alive ${READY_TIMEOUT_S}s after the coordinator restart" >&2; exit 1; }
  sleep "$POLL_INTERVAL_S"
done
health=$(curl -sf "$URL/health")
echo "$health"
jq -e --argjson w "$W" --argjson r "$R" '.w == $w and .r == $r' <<<"$health" >/dev/null \
  || { echo "/health does not report W=$W R=$R" >&2; exit 1; }
