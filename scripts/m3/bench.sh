#!/usr/bin/env bash
# Usage: bench.sh <Owner>. M3 benchmark (spec R10): W2/R2 on all M2 runs, then W1/R3 and W3/R1 on m2-a, 8 threads.
# Optional env DEADLINE_UTC (e.g. 2026-12-10T21:00:00Z): skip a comparison phase that would not finish before it.
# The quorum is always set back to W2/R2 on exit.
# A coordinator restart wipes its container logs, so they are saved per phase (coordinator-<phase>.log) first,
# together with each host's kernel "table full" count (conntrack.txt).
set -euo pipefail
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$DIR/../env.sh"
source "$DIR/ec2-ssh.sh"

[ $# -eq 1 ] && [ -n "$1" ] || { echo "Usage: $0 <Owner>" >&2; exit 1; }
OWNER=$1
MILESTONE=m3
DEFAULT_W=2
DEFAULT_R=2
COMPARE_WORKLOAD=m2-a
COMPARE_THREADS=8
COMPARE_PHASE_EST_S=1500            # stack create + 200 000 ops (M2: 521 s) + stack delete, with slack
ROOT="$DIR/../../docs/m3/evidence/bench/$(date -u +%Y%m%dT%H%M%SZ)"

HOSTS=(kv-dev-coordinator kv-dev-shard-1-r1 kv-dev-shard-1-r2 kv-dev-shard-1-r3 kv-dev-shard-2-r1 kv-dev-shard-2-r2 kv-dev-shard-2-r3)
OPEN_PHASE=""

# Best effort: a failed save must not stop the quorum restore or the benchmark.
finish_phase() { # <phase>
  local phase=$1 host
  mkdir -p "$ROOT"
  ec2_ssh kv-dev-coordinator "sudo docker logs -t kv 2>&1" > "$ROOT/coordinator-$phase.log" \
    || echo "WARNING: coordinator logs for $phase not saved" >&2
  for host in "${HOSTS[@]}"; do
    echo "$phase $host table_full=$(ec2_ssh "$host" 'sudo dmesg | grep -c "table full" || true' 2>/dev/null || echo unknown)" >> "$ROOT/conntrack.txt"
  done
  OPEN_PHASE=""
}

cleanup() {
  [ -z "$OPEN_PHASE" ] || finish_phase "$OPEN_PHASE"
  "$DIR/set-quorum.sh" "$OWNER" "$DEFAULT_W" "$DEFAULT_R" >/dev/null || echo "WARNING: quorum not restored to W$DEFAULT_W/R$DEFAULT_R" >&2
  ec2_ssh_close
}
trap cleanup EXIT

fits_before_deadline() {
  [ -z "${DEADLINE_UTC:-}" ] && return 0
  local deadline_s
  deadline_s=$(date -u -j -f %Y-%m-%dT%H:%M:%SZ "$DEADLINE_UTC" +%s 2>/dev/null || date -u -d "$DEADLINE_UTC" +%s)
  [ $(($(date -u +%s) + COMPARE_PHASE_EST_S)) -le "$deadline_s" ]
}

PHASE="w${DEFAULT_W}r${DEFAULT_R}"
OPEN_PHASE=$PHASE
"$DIR/set-quorum.sh" "$OWNER" "$DEFAULT_W" "$DEFAULT_R"
MILESTONE=$MILESTONE EVIDENCE_DIR="$ROOT/$PHASE" "$DIR/../run-bench.sh" "$OWNER"
finish_phase "$PHASE"

for wr in "1 3" "3 1"; do
  read -r w r <<<"$wr"
  if ! fits_before_deadline; then
    echo "SKIPPED W$w/R$r: would not finish before $DEADLINE_UTC" >&2
    continue
  fi
  PHASE="w${w}r${r}"
  OPEN_PHASE=$PHASE
  "$DIR/set-quorum.sh" "$OWNER" "$w" "$r"
  # Replicas keep the loaded data across a coordinator restart (spec R10), so no reload.
  MILESTONE=$MILESTONE SKIP_LOAD=1 WORKLOADS=$COMPARE_WORKLOAD THREAD_COUNTS=$COMPARE_THREADS \
    EVIDENCE_DIR="$ROOT/$PHASE" "$DIR/../run-bench.sh" "$OWNER"
  finish_phase "$PHASE"
done
echo "evidence: $ROOT"
