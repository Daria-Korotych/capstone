#!/usr/bin/env bash
# Usage: bench.sh <Owner>. M3 benchmark (spec R10): W2/R2 on all M2 runs, then W1/R3 and W3/R1 on m2-a, 8 threads.
# Optional env DEADLINE_UTC (e.g. 2026-12-10T21:00:00Z): skip a comparison phase that would not finish before it.
# The quorum is always set back to W2/R2 on exit.
set -euo pipefail
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

[ $# -eq 1 ] && [ -n "$1" ] || { echo "Usage: $0 <Owner>" >&2; exit 1; }
OWNER=$1
MILESTONE=m3
DEFAULT_W=2
DEFAULT_R=2
COMPARE_WORKLOAD=m2-a
COMPARE_THREADS=8
COMPARE_PHASE_EST_S=1500            # stack create + 200 000 ops (M2: 521 s) + stack delete, with slack
ROOT="$DIR/../../docs/m3/evidence/bench/$(date -u +%Y%m%dT%H%M%SZ)"

restore_quorum() { "$DIR/set-quorum.sh" "$OWNER" "$DEFAULT_W" "$DEFAULT_R" >/dev/null || echo "WARNING: quorum not restored to W$DEFAULT_W/R$DEFAULT_R" >&2; }
trap restore_quorum EXIT

fits_before_deadline() {
  [ -z "${DEADLINE_UTC:-}" ] && return 0
  local deadline_s
  deadline_s=$(date -u -j -f %Y-%m-%dT%H:%M:%SZ "$DEADLINE_UTC" +%s 2>/dev/null || date -u -d "$DEADLINE_UTC" +%s)
  [ $(($(date -u +%s) + COMPARE_PHASE_EST_S)) -le "$deadline_s" ]
}

"$DIR/set-quorum.sh" "$OWNER" "$DEFAULT_W" "$DEFAULT_R"
MILESTONE=$MILESTONE EVIDENCE_DIR="$ROOT/w${DEFAULT_W}r${DEFAULT_R}" "$DIR/../run-bench.sh" "$OWNER"

for wr in "1 3" "3 1"; do
  read -r w r <<<"$wr"
  if ! fits_before_deadline; then
    echo "SKIPPED W$w/R$r: would not finish before $DEADLINE_UTC" >&2
    continue
  fi
  "$DIR/set-quorum.sh" "$OWNER" "$w" "$r"
  # Replicas keep the loaded data across a coordinator restart (spec R10), so no reload.
  MILESTONE=$MILESTONE SKIP_LOAD=1 WORKLOADS=$COMPARE_WORKLOAD THREAD_COUNTS=$COMPARE_THREADS \
    EVIDENCE_DIR="$ROOT/w${w}r${r}" "$DIR/../run-bench.sh" "$OWNER"
done
echo "evidence: $ROOT"
