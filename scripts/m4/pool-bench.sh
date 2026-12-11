#!/usr/bin/env bash
# Usage: pool-bench.sh <Owner>. Spec R9a: YCSB A at 8 and 32 threads for each coordinator KV_HTTP_POOL_SIZE.
# Needs the kv-bench host up with the YCSB image and usertable loaded: KEEP_STACK=1 scripts/run-bench.sh <Owner>.
# Per run: YCSB output; coordinator CPU per request = container cgroup CPU (host side, ADR-0014: no CPU metric) divided
# by the coordinator's own kv_requests_total increase. Per pool size, after t32: kernel "table full" count on every host
# and the coordinator's TCP states towards the replicas (TIME_WAIT is what fills conntrack).
# Optional env: POOL_SIZES (space-separated), OPERATION_COUNT, EVIDENCE_DIR.
# On exit KV_HTTP_POOL_SIZE is removed from /etc/kv.env, so the coordinator returns to the image default.
set -euo pipefail
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$DIR/../env.sh"

[ $# -eq 1 ] && [ -n "$1" ] || { echo "Usage: $0 <Owner>" >&2; exit 1; }
OWNER=$1
read -r -a POOL_SIZES <<<"${POOL_SIZES:-20 40 128}"
THREAD_COUNTS=(8 32)
OPERATION_COUNT=${OPERATION_COUNT:-40000}   # M3 ran 200 000 per run; shorter to fit 6 runs into one session
WORKLOAD=m2-a
IMAGE=capstone-ycsb
APP_STACK=kv-app
COORDINATOR=kv-dev-coordinator
BENCH=kv-dev-bench
PORT=8080
N=3
EXPECTED_SHARDS=2
READY_TIMEOUT_S=60
POLL_INTERVAL_S=2
RUN_TIMEOUT_S=1200
TOKEN_TTL_S=7200
BENCH_SCOPES="read write admin"
ALL_TABLES="*"
REPLICA_PORT_HEX=1F91                       # 8081 in /proc/net/tcp
TCP_ESTABLISHED=01
TCP_TIME_WAIT=06
HOSTS=(kv-dev-coordinator kv-dev-shard-1-r1 kv-dev-shard-1-r2 kv-dev-shard-1-r3 kv-dev-shard-2-r1 kv-dev-shard-2-r2 kv-dev-shard-2-r3)
EVIDENCE_DIR=${EVIDENCE_DIR:-"$DIR/../../docs/m4/evidence/pool/$(date -u +%Y%m%dT%H%M%SZ)"}

"$DIR/../check-session.sh" >/dev/null
source "$DIR/../m3/ec2-ssh.sh"

OWNER_TAG=$(aws ec2 describe-instances --region "$AWS_REGION" \
  --filters "Name=tag:Name,Values=$COORDINATOR" Name=tag:Project,Values=capstone-kv Name=instance-state-name,Values=running \
  --query "Reservations[0].Instances[0].Tags[?Key=='Owner'].Value | [0]" --output text)
[ "$OWNER_TAG" = "$OWNER" ] || { echo "$COORDINATOR owner is '$OWNER_TAG', not '$OWNER'" >&2; ec2_ssh_close; exit 1; }
app_output() {
  aws cloudformation describe-stacks --stack-name "$APP_STACK" --region "$AWS_REGION" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text
}
URL=$(app_output CoordinatorUrl)
KV_URL="http://$(app_output CoordinatorPrivateIp):$PORT"
TOKEN=$("$DIR/issue-token.sh" bench "$BENCH_SCOPES" "$ALL_TABLES" "$TOKEN_TTL_S")

# Empty value: drop the line, so the image default applies.
set_pool() { # <size | "">
  local line=""
  [ -z "$1" ] || line="echo KV_HTTP_POOL_SIZE=$1 | sudo tee -a /etc/kv.env >/dev/null && "
  ec2_ssh "$COORDINATOR" "sudo sed -i '/^KV_HTTP_POOL_SIZE=/d' /etc/kv.env && $line sudo /usr/local/bin/kv-run" >/dev/null
  local all_alive="length == $EXPECTED_SHARDS and all(.[]; (.replicas | length) == $N and all(.replicas[]; .alive))"
  local deadline=$((SECONDS + READY_TIMEOUT_S))
  until curl -sf --max-time 3 "$URL/shards" | jq -e "$all_alive" >/dev/null 2>&1; do
    [ "$SECONDS" -lt "$deadline" ] || { echo "not all replicas alive ${READY_TIMEOUT_S}s after the coordinator restart" >&2; return 1; }
    sleep "$POLL_INTERVAL_S"
  done
}

cleanup() {
  set_pool "" || echo "WARNING: KV_HTTP_POOL_SIZE not removed from /etc/kv.env on $COORDINATOR" >&2
  ec2_ssh_close
}
trap cleanup EXIT

ec2_ssh "$BENCH" docker image inspect "$IMAGE" >/dev/null 2>&1 \
  || { echo "$BENCH with $IMAGE not found: run KEEP_STACK=1 scripts/run-bench.sh $OWNER first" >&2; exit 1; }

coordinator_cpu_us() {
  ec2_ssh "$COORDINATOR" 'id=$(sudo docker inspect -f "{{.Id}}" kv) && sudo awk "/^usage_usec/ {print \$2}" /sys/fs/cgroup/system.slice/docker-$id.scope/cpu.stat'
}
coordinator_requests() {
  ec2_ssh "$COORDINATOR" "curl -sf http://localhost:$PORT/metrics" | awk '/^kv_requests_total\{/ { n += $NF } END { printf "%d\n", n }'
}
coordinator_tcp() {
  ec2_ssh "$COORDINATOR" 'sudo nsenter -t "$(sudo docker inspect -f "{{.State.Pid}}" kv)" -n cat /proc/net/tcp' \
    | awk -v port=":$REPLICA_PORT_HEX" -v est="$TCP_ESTABLISHED" -v tw="$TCP_TIME_WAIT" '
        NR > 1 && $3 ~ port"$" { if ($4 == est) e++; else if ($4 == tw) t++ }
        END { printf "coordinator -> replicas: ESTABLISHED=%d TIME_WAIT=%d\n", e, t }'
}

mkdir -p "$EVIDENCE_DIR"
{
  echo "time_utc: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "kv_app_image_tag: $(aws cloudformation describe-stacks --stack-name "$APP_STACK" --region "$AWS_REGION" --query "Stacks[0].Parameters[?ParameterKey=='ImageTag'].ParameterValue" --output text)"
  echo "workload: $WORKLOAD operationcount=$OPERATION_COUNT threads=${THREAD_COUNTS[*]} pool_sizes=${POOL_SIZES[*]}"
  echo "coordinator_health: $(curl -sf "$URL/health")"
} > "$EVIDENCE_DIR/conditions.txt"

for pool in "${POOL_SIZES[@]}"; do
  set_pool "$pool"
  for threads in "${THREAD_COUNTS[@]}"; do
    out="$EVIDENCE_DIR/pool$pool-t$threads.txt"
    cpu0=$(coordinator_cpu_us); req0=$(coordinator_requests)
    # YCSB echoes its command line, token included, to stderr only: evidence takes stdout.
    ec2_ssh "$BENCH" timeout "$RUN_TIMEOUT_S" docker run --rm "$IMAGE" -t -P "/workloads/$WORKLOAD" -threads "$threads" \
      -p operationcount="$OPERATION_COUNT" -p kv.url="$KV_URL" -p kv.token="$TOKEN" 2>/dev/null > "$out"
    cpu1=$(coordinator_cpu_us); req1=$(coordinator_requests)
    echo "coordinator_cpu_us=$((cpu1 - cpu0)) coordinator_requests=$((req1 - req0))" >> "$out"
    awk -F', ' -v run="pool $pool t$threads" -v cpu=$((cpu1 - cpu0)) -v req=$((req1 - req0)) '
      /^\[OVERALL\], Throughput/ { tp = $3 }
      /^\[(READ|UPDATE)\], 99thPercentileLatency/ { p99[substr($1, 2, length($1) - 2)] = $3 }
      /Return=ERROR/ { errors += $3 }
      END {
        printf "%s: throughput=%.1f ops/s READ p99=%s us UPDATE p99=%s us errors=%d cpu_per_request=%.0f us\n",
          run, tp, p99["READ"], p99["UPDATE"], errors, (req ? cpu / req : 0)
      }' "$out" | tee -a "$EVIDENCE_DIR/summary.txt"
  done
  {
    echo "pool $pool $(coordinator_tcp)"
    echo "pool $pool coordinator nf_conntrack count/max: $(ec2_ssh "$COORDINATOR" 'cat /proc/sys/net/netfilter/nf_conntrack_count /proc/sys/net/netfilter/nf_conntrack_max | paste -sd/')"
    for host in "${HOSTS[@]}"; do
      echo "pool $pool $host table_full=$(ec2_ssh "$host" 'sudo dmesg | grep -c "table full" || true' 2>/dev/null || echo unknown)"
    done
  } | tee -a "$EVIDENCE_DIR/conntrack.txt"
done
echo "evidence: $EVIDENCE_DIR"
