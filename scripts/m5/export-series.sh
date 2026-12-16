#!/usr/bin/env bash
# Usage: export-series.sh <profile> <start> <end> [<out-dir>]. Exports p99, throughput and ring size from Prometheus
# query_range as CSV (time_utc,labels,value). <start>/<end> are RFC 3339 UTC, e.g. 2026-12-15T10:00:00Z.
# Prometheus URL: env KV_PROM_URL, else the kv-monitoring PrometheusUrl output.
set -euo pipefail
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

STEP_S=15
MONITORING_STACK=kv-monitoring
# The inner expression of the HighP99 alert (monitoring/grafana/provisioning/alerting/rules.yml).
P99_QUERY='histogram_quantile(0.99, sum by (op, le) (rate(kv_request_duration_seconds_bucket[1m])))'
THROUGHPUT_QUERY='sum(rate(kv_requests_total[1m]))'
SHARDS_QUERY='kv_ring_shards'

[ $# -ge 3 ] && [ $# -le 4 ] || { echo "Usage: $0 <profile> <start> <end> [<out-dir>]" >&2; exit 1; }
PROFILE=$1
OUT_DIR=${4:-"$DIR/../../docs/m5/evidence/bench/$PROFILE-$(date -u +%Y%m%dT%H%M%SZ)"}
for tool in curl jq; do
  command -v "$tool" >/dev/null || { echo "$tool is required" >&2; exit 1; }
done

epoch() {
  date -u -d "$1" +%s 2>/dev/null || date -u -j -f %Y-%m-%dT%H:%M:%SZ "$1" +%s
}
START=$(epoch "$2")
END=$(epoch "$3")

if [ -z "${KV_PROM_URL:-}" ]; then
  source "$DIR/../env.sh"
  KV_PROM_URL=$(aws cloudformation describe-stacks --stack-name "$MONITORING_STACK" --region "$AWS_REGION" \
    --query "Stacks[0].Outputs[?OutputKey=='PrometheusUrl'].OutputValue" --output text)
fi

mkdir -p "$OUT_DIR"
export_csv() { # name, query
  curl -sf --max-time 60 "$KV_PROM_URL/api/v1/query_range" --data-urlencode "query=$2" \
    --data-urlencode "start=$START" --data-urlencode "end=$END" --data-urlencode "step=$STEP_S" \
    | jq -r '["time_utc","labels","value"], (.data.result[] | (.metric | to_entries | map("\(.key)=\(.value)") | join(";")) as $l
        | .values[] | [(.[0] | todate), $l, .[1]]) | @csv' > "$OUT_DIR/$1.csv"
  echo "$OUT_DIR/$1.csv: $(($(wc -l < "$OUT_DIR/$1.csv") - 1)) rows"
}
export_csv p99 "$P99_QUERY"
export_csv throughput "$THROUGHPUT_QUERY"
export_csv ring-shards "$SHARDS_QUERY"
