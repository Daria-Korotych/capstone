#!/usr/bin/env bash
# Usage: trace.sh <trace_id>. Collects one trace's log lines from all kv-app hosts, merged in time order, one JSON per line with "host" added.
set -euo pipefail
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
source "$DIR/../env.sh"

[ $# -eq 1 ] || { echo "Usage: $0 <trace_id>" >&2; exit 1; }
TRACE_ID=$1
# What the services accept for X-Trace-Id (kv.obs.logs); it also keeps the id safe inside the remote command.
TRACE_ID_RE='^[A-Za-z0-9._-]{1,64}$'
[[ "$TRACE_ID" =~ $TRACE_ID_RE ]] || { echo "trace id must match $TRACE_ID_RE" >&2; exit 1; }
HOSTS=(kv-dev-coordinator kv-dev-shard-1-r1 kv-dev-shard-1-r2 kv-dev-shard-1-r3 kv-dev-shard-2-r1 kv-dev-shard-2-r2 kv-dev-shard-2-r3)
command -v jq >/dev/null || { echo "jq is required" >&2; exit 1; }
"$DIR/../check-session.sh" >/dev/null

source "$DIR/../m3/ec2-ssh.sh"
trap ec2_ssh_close EXIT

pids=()
for host in "${HOSTS[@]}"; do
  # A docker failure must fail the host; grep finding nothing (a host the request never touched) must not.
  ec2_ssh "$host" "logs=\$(sudo docker logs kv 2>&1) || { echo \"\$logs\" >&2; exit 1; }; grep -F -- '$TRACE_ID' <<<\"\$logs\" || true" \
    > "$EC2_SSH_DIR/$host.log" &
  pids+=($!)
done
failed=0
for pid in "${pids[@]}"; do wait "$pid" || failed=1; done
[ $failed = 0 ] || { echo "log collection failed on some host" >&2; exit 1; }

for host in "${HOSTS[@]}"; do
  # grep -F is only a prefilter: it also matches longer ids and the id inside other fields.
  jq -Rc --arg host "$host" --arg id "$TRACE_ID" 'fromjson? | select(.trace_id == $id) | {host: $host} + .' "$EC2_SSH_DIR/$host.log"
done | jq -sc 'sort_by(.ts)[]'
