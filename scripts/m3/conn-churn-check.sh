#!/usr/bin/env bash
# Usage: conn-churn-check.sh [coordinator-url]. Against the local docker compose cluster: 64 concurrent clients for 20 s,
# then counts the coordinator container's TCP connections to the replicas by state. TIME_WAIT is what fills conntrack.
set -euo pipefail
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
BASE=${1:-http://localhost:8080}
CONCURRENCY=64
DURATION_S=20
TCP_ESTABLISHED=01
TCP_TIME_WAIT=06
PY="$DIR/../../.venv/bin/python"

"$PY" - "$BASE" "$CONCURRENCY" "$DURATION_S" <<'PY'
import asyncio, sys, time, httpx

base, concurrency, duration = sys.argv[1], int(sys.argv[2]), float(sys.argv[3])
table = f"churn_{int(time.time())}"

async def worker(client, n, deadline, counts):
    i = 0
    while time.monotonic() < deadline:
        key = f"w{n}-{i % 50}"
        url = f"{base}/tables/{table}/items/{key}"
        r = await client.put(url, json={"v": i})
        counts[r.status_code] = counts.get(r.status_code, 0) + 1
        r = await client.get(url)
        counts[r.status_code] = counts.get(r.status_code, 0) + 1
        i += 1

async def main():
    limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
    async with httpx.AsyncClient(limits=limits, timeout=10) as client:
        await client.post(f"{base}/tables", json={"name": table, "partition_key": "id"})
        counts = {}
        deadline = time.monotonic() + duration
        await asyncio.gather(*(worker(client, n, deadline, counts) for n in range(concurrency)))
    print("status counts:", counts)

asyncio.run(main())
PY

# Port 8081 is the replica listener; /proc/net/tcp is hex: remote port 1F91, state in column 4.
docker compose exec -T coordinator python - "$TCP_ESTABLISHED" "$TCP_TIME_WAIT" <<'PY'
import sys
names = {sys.argv[1]: "ESTABLISHED", sys.argv[2]: "TIME_WAIT"}
counts = dict.fromkeys(names.values(), 0)
for line in open("/proc/net/tcp").read().splitlines()[1:]:
    f = line.split()
    if f[2].endswith(":1F91") and f[3] in names:
        counts[names[f[3]]] += 1
print("coordinator -> replicas:", counts)
PY
