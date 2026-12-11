#!/usr/bin/env bash
# Checks kv-monitoring from the operator's machine: all kv targets scraped, Grafana healthy, alert rules provisioned.
set -euo pipefail
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$DIR/env.sh"
"$DIR/check-session.sh" >/dev/null

for tool in curl jq; do
  command -v "$tool" >/dev/null || { echo "FAIL $tool is required but not installed" >&2; exit 1; }
done

STACK=kv-monitoring
EXPECTED_TARGETS=7
EXPECTED_RULES=3
# Boot + image pulls, then one SD refresh (30 s) and a scrape.
TARGETS_WAIT_S=300
GRAFANA_WAIT_S=300
FAILED=0

out() { aws cloudformation describe-stacks --stack-name "$STACK" --region "$AWS_REGION" --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
report() { if [ "$2" = 0 ]; then echo "PASS $1"; else echo "FAIL $1"; FAILED=1; fi; }
check() { local name=$1; shift; if "$@" >/dev/null 2>&1; then report "$name" 0; else report "$name" 1; fi; }
wait_for() { # seconds, command...
  local deadline=$((SECONDS + $1)); shift
  until "$@" >/dev/null 2>&1; do [ "$SECONDS" -lt "$deadline" ] || return 1; sleep 5; done
}

GRAFANA=$(out GrafanaUrl)
PROMETHEUS=$(out PrometheusUrl)

targets_up() {
  curl -sf --max-time 5 "$PROMETHEUS/api/v1/query" --data-urlencode 'query=count(up{job="kv"} == 1)' \
    | jq -e ".data.result[0].value[1] == \"$EXPECTED_TARGETS\""
}
grafana_ok() { curl -sf --max-time 5 "$GRAFANA/api/health" | jq -e '.database == "ok"'; }
# Anonymous Viewer may read rules; no admin password leaves the host.
rules_loaded() {
  curl -sf --max-time 5 "$GRAFANA/api/prometheus/grafana/api/v1/rules" \
    | jq -e "[.data.groups[].rules[]] | length == $EXPECTED_RULES"
}

check "$EXPECTED_TARGETS targets up == 1 (<=${TARGETS_WAIT_S}s)" wait_for $TARGETS_WAIT_S targets_up
check "grafana /api/health ok (<=${GRAFANA_WAIT_S}s)" wait_for $GRAFANA_WAIT_S grafana_ok
check "$EXPECTED_RULES alert rules loaded (<=${GRAFANA_WAIT_S}s)" wait_for $GRAFANA_WAIT_S rules_loaded

if [ $FAILED = 0 ]; then echo "PASS verify-monitoring"; else echo "FAIL verify-monitoring"; fi
exit $FAILED
