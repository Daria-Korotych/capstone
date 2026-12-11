#!/bin/sh
# Renders prometheus.yml with the coordinator's SD URL from the environment, then runs Prometheus.
set -eu
: "${KV_SD_URL:?set KV_SD_URL to the coordinator /sd/targets URL}"
sed "s|http://kv-sd.invalid/sd/targets|$KV_SD_URL|" /etc/prometheus/prometheus.yml > /tmp/prometheus.yml
exec /bin/prometheus \
  --config.file=/tmp/prometheus.yml \
  --storage.tsdb.path=/prometheus \
  --storage.tsdb.retention.time=24h \
  --web.listen-address=:9090
