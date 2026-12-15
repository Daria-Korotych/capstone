#!/usr/bin/env bash
# Usage: scaling-bench.sh <Owner> gradual|spike|sustained. Spec R8 load profiles on workload m2-a, run through run-bench.sh.
# The autoscaler is NOT started here: run `python -m kv.autoscaler --loop` in another terminal first.
# Each profile must start from one shard (ring == ["shard-1"]); the script refuses otherwise.
# Env: DRY_RUN=1 prints the stage plan without touching AWS; SKIP_LOAD=1 when m2-a data is already loaded
# (recommended from the second profile on); KV_COORDINATOR_URL overrides the kv-app CoordinatorUrl output.
# kv-bench is kept (KEEP_STACK=1) between profiles: delete it by hand afterwards.
set -euo pipefail
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

GRADUAL_STAGE_S=180      # R8: 3 min per step
SPIKE_S=600              # R8: 10 min
SUSTAINED_S=1200         # R8: 20 min
SPIKE_THREADS=32
WORKLOAD=m2-a
UNREACHABLE_OPERATION_COUNT=1000000000   # stages end on time, never on operation count
EXPECTED_RING='["shard-1"]'
APP_STACK=kv-app

usage() { echo "Usage: $0 <Owner> gradual|spike|sustained" >&2; exit 1; }
[ $# -eq 2 ] && [ -n "$1" ] || usage
OWNER=$1
PROFILE=$2
case "$PROFILE" in
  gradual)   STAGES="1:$GRADUAL_STAGE_S 4:$GRADUAL_STAGE_S 8:$GRADUAL_STAGE_S 16:$GRADUAL_STAGE_S 32:$GRADUAL_STAGE_S" ;;
  spike)     STAGES="$SPIKE_THREADS:$SPIKE_S" ;;
  sustained) STAGES="$SPIKE_THREADS:$SUSTAINED_S" ;;   # load 0 afterwards = the script ends; watch scale-down in Grafana
  *) usage ;;
esac
EVIDENCE_DIR=${EVIDENCE_DIR:-"$DIR/../../docs/m5/evidence/bench/$PROFILE-$(date -u +%Y%m%dT%H%M%SZ)"}

if [ "${DRY_RUN:-0}" = 1 ]; then
  echo "DRY_RUN: would require ring == $EXPECTED_RING at \${KV_COORDINATOR_URL:-$APP_STACK CoordinatorUrl}/health"
  total=0
  for stage in $STAGES; do
    echo "DRY_RUN: ycsb -t -P /workloads/$WORKLOAD -threads ${stage%%:*} -p maxexecutiontime=${stage#*:}"
    total=$((total + ${stage#*:}))
  done
  echo "DRY_RUN: total ${total}s; then load 0"
  echo "DRY_RUN: KEEP_STACK=1 WORKLOADS=$WORKLOAD THREAD_COUNTS=\"$STAGES\" OPERATION_COUNT=$UNREACHABLE_OPERATION_COUNT MILESTONE=m5 EVIDENCE_DIR=$EVIDENCE_DIR run-bench.sh $OWNER"
  exit 0
fi

source "$DIR/../env.sh"
for tool in curl jq aws; do
  command -v "$tool" >/dev/null || { echo "$tool is required" >&2; exit 1; }
done

APP_URL=${KV_COORDINATOR_URL:-$(aws cloudformation describe-stacks --stack-name "$APP_STACK" --region "$AWS_REGION" \
  --query "Stacks[0].Outputs[?OutputKey=='CoordinatorUrl'].OutputValue" --output text)}
RING=$(curl -sf --max-time 5 "$APP_URL/health" | jq -c '.ring') || { echo "cannot read $APP_URL/health" >&2; exit 1; }
[ "$RING" = "$EXPECTED_RING" ] || { echo "ring is $RING, expected $EXPECTED_RING: scale down to one shard first" >&2; exit 1; }

echo "REMINDER: the autoscaler must be running in another terminal: python -m kv.autoscaler --loop" >&2
echo "profile $PROFILE: stages $STAGES (threads:seconds), then load 0" >&2
KEEP_STACK=1 WORKLOADS=$WORKLOAD THREAD_COUNTS="$STAGES" OPERATION_COUNT=$UNREACHABLE_OPERATION_COUNT \
  MILESTONE=m5 EVIDENCE_DIR="$EVIDENCE_DIR" "$DIR/../run-bench.sh" "$OWNER"
echo "load stopped. Export series: scripts/m5/export-series.sh $PROFILE <start-utc> <end-utc>" >&2
