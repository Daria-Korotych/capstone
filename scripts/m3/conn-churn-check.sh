#!/usr/bin/env bash
# Usage: conn-churn-check.sh [coordinator-url]. Against the local docker compose cluster: 64 concurrent clients for 20 s,
# then counts the coordinator container's TCP connections to the replicas by state. TIME_WAIT is what fills conntrack.
# Signs a bench token with the private key at $KV_JWT_KEY (default ~/.config/kv/jwt-ed25519.pem).
set -euo pipefail
DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
BASE=${1:-http://localhost:8080}
CONCURRENCY=64
DURATION_S=20
TCP_ESTABLISHED=01
TCP_TIME_WAIT=06
PY="$DIR/../../.venv/bin/python"
TOKEN_TTL_S=3600
# Passed through the environment, not argv, so it stays out of the process list.
KV_TOKEN=$("$DIR/../m4/issue-token.sh" bench "read write admin" "*" "$TOKEN_TTL_S")
export KV_TOKEN

"$PY" - "$BASE" "$CONCURRENCY" "$DURATION_S" <<'PY'
import asyncio, os, sys, time, httpx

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
    headers = {"Authorization": f"Bearer {os.environ['KV_TOKEN']}"}
    async with httpx.AsyncClient(limits=limits, timeout=10, headers=headers) as client:
        await client.post(f"{base}/tables", json={"name": table, "partition_key": "id"})
        counts = {}
        deadline = time.monotonic() + duration
        await asyncio.gather(*(worker(client, n, deadline, counts) for n in range(concurrency)))
    print("status counts:", counts)

asyncio.run(main())
PY

# Port 8081 is the replica listener; /proc/net/tcp is hex: remote port 1F91, state in column 4.
# docker-compose.yml refuses to parse without KV_JWT_PUBLIC_KEY; exec never uses its value.
KV_JWT_PUBLIC_KEY=${KV_JWT_PUBLIC_KEY:-unused} docker compose exec -T coordinator python - "$TCP_ESTABLISHED" "$TCP_TIME_WAIT" <<'PY'
import sys
names = {sys.argv[1]: "ESTABLISHED", sys.argv[2]: "TIME_WAIT"}
counts = dict.fromkeys(names.values(), 0)
for line in open("/proc/net/tcp").read().splitlines()[1:]:
    f = line.split()
    if f[2].endswith(":1F91") and f[3] in names:
        counts[names[f[3]]] += 1
print("coordinator -> replicas:", counts)
PY
