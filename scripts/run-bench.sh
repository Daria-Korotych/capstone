#!/usr/bin/env bash
# Runs YCSB (workloads m2-a and m2-c) from a short-lived EC2 client against a deployed kv-app.
# The kv-bench stack is deleted on exit unless KEEP_STACK=1 (then later runs and scripts/m4/demo-alerts.sh reuse it;
# delete it by hand afterwards).
# Optional env (defaults reproduce M2): WORKLOADS, THREAD_COUNTS (space-separated), EVIDENCE_DIR, MILESTONE,
# SKIP_LOAD=1 (data already loaded; quorum changes do not touch replicas), OPERATION_COUNT (overrides the workload's).
# A THREAD_COUNTS entry may be <threads>:<seconds>: that run stops after <seconds> (YCSB maxexecutiontime), so set an
# OPERATION_COUNT it cannot reach first. Used by scripts/m5/scaling-bench.sh.
# Signs its own bench token with the private key at $KV_JWT_KEY (default ~/.config/kv/jwt-ed25519.pem).
set -euo pipefail
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$DIR/env.sh"

[ $# -ge 1 ] && [ -n "$1" ] || { echo "Usage: $0 <Owner>" >&2; exit 1; }
OWNER=$1
BENCH_STACK=kv-bench
APP_STACK=kv-app
IMAGE=capstone-ycsb
IMAGE_PLATFORM=linux/amd64          # EC2 instances are x86_64; the local machine may be arm64
SSH_USER=ec2-user
SSH_READY_TIMEOUT_S=300
SSH_POLL_INTERVAL_S=10
LOAD_WORKLOAD=m2-a
LOAD_THREADS=8
read -r -a WORKLOADS <<<"${WORKLOADS:-m2-a m2-c}"
read -r -a THREAD_COUNTS <<<"${THREAD_COUNTS:-1 8 32}"
MILESTONE=${MILESTONE:-m2}
SKIP_LOAD=${SKIP_LOAD:-0}
KEEP_STACK=${KEEP_STACK:-0}
OPERATION_COUNT=${OPERATION_COUNT:-}
COORDINATOR_PORT=8080
RUN_TIMEOUT_S=1800                  # upper bound for one remote YCSB run
VNODES=200                          # DEFAULT_VNODES in src/kv/settings.py
BENCH_SCOPES="read write admin"
BENCH_TOKEN_TTL_S=28800             # 8 h, spec R7 bench token
EVIDENCE_DIR=${EVIDENCE_DIR:-"$DIR/../docs/m2/evidence/bench/$(date -u +%Y%m%dT%H%M%SZ)"}

"$DIR/check-session.sh" >/dev/null
# YCSB echoes its command line, token included, to stderr only: evidence files take stdout.
TOKEN=$("$DIR/m4/issue-token.sh" bench "$BENCH_SCOPES" "*" "$BENCH_TOKEN_TTL_S")

WORK=$(mktemp -d)
cleanup() {
  local rc=$?
  trap - EXIT
  if [ "$KEEP_STACK" = 1 ]; then
    echo "keeping stack $BENCH_STACK (KEEP_STACK=1): delete it by hand" >&2
  else
    echo "deleting stack $BENCH_STACK" >&2
    aws cloudformation delete-stack --stack-name "$BENCH_STACK" --region "$AWS_REGION" || true
    aws cloudformation wait stack-delete-complete --stack-name "$BENCH_STACK" --region "$AWS_REGION" || echo "WARNING: $BENCH_STACK not confirmed deleted; delete it by hand" >&2
  fi
  rm -rf "$WORK"
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

if [ -z "${OPERATOR_CIDR:-}" ]; then
  IP=$(curl -sf --max-time 5 https://checkip.amazonaws.com | tr -d '[:space:]') || { echo "cannot detect operator IP; set OPERATOR_CIDR" >&2; exit 1; }
  OPERATOR_CIDR=$IP/32
fi
case "$OPERATOR_CIDR" in */0) echo "refusing CIDR with /0 prefix: open to the world" >&2; exit 1;; esac

app_output() {
  aws cloudformation describe-stacks --stack-name "$APP_STACK" --region "$AWS_REGION" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text
}
COORDINATOR_PRIVATE_IP=$(app_output CoordinatorPrivateIp 2>/dev/null) && [ -n "$COORDINATOR_PRIVATE_IP" ] && [ "$COORDINATOR_PRIVATE_IP" != None ] \
  || { echo "stack $APP_STACK missing or has no CoordinatorPrivateIp output: deploy it first (scripts/deploy-app.sh)" >&2; exit 1; }
COORDINATOR_PUBLIC_IP=$(app_output CoordinatorPublicIp)
COORDINATOR_ID=$(aws ec2 describe-instances --region "$AWS_REGION" \
  --filters Name=tag:Name,Values=kv-dev-coordinator Name=instance-state-name,Values=running \
  --query 'Reservations[0].Instances[0].InstanceId' --output text)
[ -n "$COORDINATOR_ID" ] && [ "$COORDINATOR_ID" != None ] || { echo "coordinator instance not found" >&2; exit 1; }

# Build first: fail before paying for an instance.
echo "building $IMAGE ($IMAGE_PLATFORM)" >&2
docker build --platform "$IMAGE_PLATFORM" -t "$IMAGE" "$DIR/../bench"

# A stack that failed on first create cannot be updated, only deleted.
STATUS=$(aws cloudformation describe-stacks --stack-name "$BENCH_STACK" --region "$AWS_REGION" --query 'Stacks[0].StackStatus' --output text 2>/dev/null || true)
if [ "$STATUS" = ROLLBACK_COMPLETE ]; then
  aws cloudformation delete-stack --stack-name "$BENCH_STACK" --region "$AWS_REGION"
  aws cloudformation wait stack-delete-complete --stack-name "$BENCH_STACK" --region "$AWS_REGION"
fi

aws cloudformation deploy --region "$AWS_REGION" --stack-name "$BENCH_STACK" \
  --template-file "$DIR/../infra/bench.yaml" \
  --parameter-overrides OperatorCidr="$OPERATOR_CIDR" Owner="$OWNER" Milestone="$MILESTONE" \
  --tags Project=capstone-kv Milestone="$MILESTONE" Owner="$OWNER" Environment=dev \
  --no-fail-on-empty-changeset

bench_output() {
  aws cloudformation describe-stacks --stack-name "$BENCH_STACK" --region "$AWS_REGION" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text
}
BENCH_IP=$(bench_output BenchPublicIp)
BENCH_ID=$(bench_output BenchInstanceId)

KEY="$WORK/key"
ssh-keygen -q -t ed25519 -N '' -f "$KEY"
SSH_OPTS=(-i "$KEY" -o IdentitiesOnly=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null
  -o LogLevel=ERROR -o ConnectTimeout=10 -o ServerAliveInterval=30)

# The pushed key is valid for 60 s, so push right before each ssh burst.
push_key() {
  aws ec2-instance-connect send-ssh-public-key --region "$AWS_REGION" --instance-id "$1" \
    --instance-os-user "$SSH_USER" --ssh-public-key "file://$KEY.pub" >/dev/null
}
bench_ssh() { push_key "$BENCH_ID"; ssh "${SSH_OPTS[@]}" "$SSH_USER@$BENCH_IP" "$@"; }
coordinator_ssh() { push_key "$COORDINATOR_ID"; ssh "${SSH_OPTS[@]}" "$SSH_USER@$COORDINATOR_PUBLIC_IP" "$@"; }

echo "waiting for docker on bench instance (max ${SSH_READY_TIMEOUT_S}s)" >&2
DEADLINE=$((SECONDS + SSH_READY_TIMEOUT_S))
until bench_ssh docker info >/dev/null 2>&1; do
  [ $SECONDS -lt $DEADLINE ] || { echo "bench instance not ready after ${SSH_READY_TIMEOUT_S}s" >&2; exit 1; }
  sleep "$SSH_POLL_INTERVAL_S"
done

push_key "$BENCH_ID"
echo "shipping $IMAGE" >&2
docker save "$IMAGE" | gzip | ssh "${SSH_OPTS[@]}" "$SSH_USER@$BENCH_IP" docker load >&2

mkdir -p "$EVIDENCE_DIR"
KV_URL="http://$COORDINATOR_PRIVATE_IP:$COORDINATOR_PORT"
ycsb() { bench_ssh timeout "$RUN_TIMEOUT_S" docker run --rm "$IMAGE" "$@" -p "kv.url=$KV_URL" -p "kv.token=$TOKEN"; }

if [ "$SKIP_LOAD" = 1 ]; then
  echo "skipping load: data already in place" >&2
else
  echo "load $LOAD_WORKLOAD" >&2
  ycsb -load -P "/workloads/$LOAD_WORKLOAD" -threads "$LOAD_THREADS" > "$EVIDENCE_DIR/load-$LOAD_WORKLOAD.txt"
fi

# Per-node item counts right after the load, read from the coordinator host (shards are private).
{
  coordinator_ssh "curl -s http://localhost:$COORDINATOR_PORT/shards | grep -o 'http://[^\"]*' | while read -r url; do echo \"\$url\"; curl -s \"\$url/health\"; echo; done"
} > "$EVIDENCE_DIR/shards.txt"

instance_type() {
  aws ec2 describe-instances --region "$AWS_REGION" --filters "Name=tag:Name,Values=$1" Name=instance-state-name,Values=running \
    --query 'Reservations[].Instances[].InstanceType' --output text
}
workload_prop() { grep "^$2=" "$DIR/../bench/workloads/$1" | cut -d= -f2; }
{
  echo "time_utc: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "kv_app_image_tag: $(aws cloudformation describe-stacks --stack-name "$APP_STACK" --region "$AWS_REGION" --query "Stacks[0].Parameters[?ParameterKey=='ImageTag'].ParameterValue" --output text)"
  echo "coordinator_instance_type: $(instance_type kv-dev-coordinator)"
  echo "shard_instance_types: $(instance_type 'kv-dev-shard-*' | tr '\t' ' ')"
  echo "bench_instance_type: $(instance_type kv-dev-bench)"
  echo "shard_nodes: $(grep -c '^http' "$EVIDENCE_DIR/shards.txt")"
  echo "vnodes: $VNODES"
  for workload in "${WORKLOADS[@]}"; do
    echo "$workload: recordcount=$(workload_prop "$workload" recordcount) operationcount=${OPERATION_COUNT:-$(workload_prop "$workload" operationcount)}"
  done
  echo "threads: ${THREAD_COUNTS[*]}"
  echo "coordinator_health: $(coordinator_ssh "curl -s http://localhost:$COORDINATOR_PORT/health")"
} > "$EVIDENCE_DIR/conditions.txt"

for workload in "${WORKLOADS[@]}"; do
  for entry in "${THREAD_COUNTS[@]}"; do
    threads=${entry%%:*}
    max_s=; [ "$entry" = "$threads" ] || max_s=${entry#*:}
    out="$EVIDENCE_DIR/$workload-t$threads.txt"
    ycsb -t -P "/workloads/$workload" -threads "$threads" ${OPERATION_COUNT:+-p "operationcount=$OPERATION_COUNT"} ${max_s:+-p "maxexecutiontime=$max_s"} > "$out"
    awk -F', ' -v run="$workload t$threads" '
      /^\[OVERALL\], Throughput/ { tp = $3 }
      /^\[(READ|UPDATE)\], 50thPercentileLatency/ { p50[substr($1, 2, length($1) - 2)] = $3 }
      /^\[(READ|UPDATE)\], 95thPercentileLatency/ { p95[substr($1, 2, length($1) - 2)] = $3 }
      /^\[(READ|UPDATE)\], 99thPercentileLatency/ { p99[substr($1, 2, length($1) - 2)] = $3 }
      /Return=ERROR/ { errors += $3 }
      END {
        printf "%s: throughput=%s ops/s", run, tp
        n = split("READ UPDATE", ops, " ")
        for (i = 1; i <= n; i++) if (ops[i] in p99) printf " %s p50/p95/p99=%s/%s/%s us", ops[i], p50[ops[i]], p95[ops[i]], p99[ops[i]]
        printf " errors=%d\n", errors
        if (errors > 0) print "WARNING: " run " had " errors " failed operations" > "/dev/stderr"
      }
    ' "$out"
  done
done
echo "evidence: $EVIDENCE_DIR"
