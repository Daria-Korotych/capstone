#!/usr/bin/env bash
# Usage: shard2.sh up|down|status. Manual control of the three shard-2 ASGs of kv-app (R10 measurement, runbook).
# Changes capacity only: the ring is not touched, so run down only after PUT /ring [shard-1] has finished migrating.
set -euo pipefail
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$DIR/../env.sh"

STACK=kv-app
UP_CAPACITY=1
DOWN_CAPACITY=0
DOWN_WAIT_S=600
POLL_S=10

usage() { echo "Usage: $0 up|down|status" >&2; exit 1; }
[ $# -eq 1 ] || usage

NAMES=$(aws cloudformation describe-stacks --stack-name "$STACK" --region "$AWS_REGION" \
  --query "Stacks[0].Outputs[?OutputKey=='Shard2AsgNames'].OutputValue" --output text)
[ -n "$NAMES" ] && [ "$NAMES" != None ] || { echo "stack $STACK has no Shard2AsgNames output" >&2; exit 1; }
IFS=, read -r -a ASGS <<< "$NAMES"

set_capacity() {
  for asg in "${ASGS[@]}"; do
    aws autoscaling set-desired-capacity --region "$AWS_REGION" --auto-scaling-group-name "$asg" --desired-capacity "$1"
  done
}
# Instances still terminating count: the 9-instance cap applies until they are gone.
instance_count() {
  aws autoscaling describe-auto-scaling-groups --region "$AWS_REGION" --auto-scaling-group-names "${ASGS[@]}" \
    --query 'length(AutoScalingGroups[].Instances[])' --output text
}

case "$1" in
  up)
    # Idempotent repeat of deploy-app.sh: a replacement of a dead leader would be an empty instance tagged leader.
    for asg in "${ASGS[@]}"; do
      aws autoscaling suspend-processes --region "$AWS_REGION" --auto-scaling-group-name "$asg" --scaling-processes ReplaceUnhealthy AZRebalance
    done
    set_capacity "$UP_CAPACITY"
    echo "shard-2 desired capacity $UP_CAPACITY at $(date -u +%Y-%m-%dT%H:%M:%SZ)"
    ;;
  down)
    set_capacity "$DOWN_CAPACITY"
    deadline=$((SECONDS + DOWN_WAIT_S))
    until [ "$(instance_count)" = 0 ]; do
      [ "$SECONDS" -lt "$deadline" ] || { echo "shard-2 still has instances after ${DOWN_WAIT_S}s" >&2; exit 1; }
      sleep "$POLL_S"
    done
    echo "shard-2 has 0 instances"
    ;;
  status)
    aws autoscaling describe-auto-scaling-groups --region "$AWS_REGION" --auto-scaling-group-names "${ASGS[@]}" \
      --query 'AutoScalingGroups[].[AutoScalingGroupName, DesiredCapacity, join(`,`, Instances[].LifecycleState)]' --output text
    ;;
  *) usage ;;
esac
