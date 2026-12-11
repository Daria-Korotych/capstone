#!/bin/sh
# Renders prometheus.yml with the coordinator's SD URL from the environment, then runs Prometheus.
set -eu
: "${KV_SD_URL:?set KV_SD_URL to the coordinator /sd/targets URL}"
# Shell substitution, not sed: a URL may contain any delimiter character.
placeholder=http://kv-sd.invalid/sd/targets
template=$(cat /etc/prometheus/prometheus.yml)
printf '%s\n' "${template//$placeholder/$KV_SD_URL}" > /tmp/prometheus.yml
exec /bin/prometheus \
  --config.file=/tmp/prometheus.yml \
  --storage.tsdb.path=/prometheus \
  --storage.tsdb.retention.time=24h \
  --web.listen-address=:9090
