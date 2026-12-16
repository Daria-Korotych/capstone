#!/usr/bin/env bash
# Usage: approve.sh <proposal-id>. Shows an ops-agent proposal, re-checks its evidence, asks y/N, executes. Needs KV_PROM_URL.
set -euo pipefail
python -m kv.autoscaler.approve "$1"
