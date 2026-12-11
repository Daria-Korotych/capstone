import asyncio
import os
import sys

import httpx

from kv.mcp.server import build_server

URL_ENV = "KV_MCP_URL"
TOKEN_ENV = "KV_MCP_TOKEN"
REQUEST_TIMEOUT_S = 10.0


def main() -> None:
    url, token = os.environ.get(URL_ENV), os.environ.get(TOKEN_ENV)
    if not url or not token:
        sys.exit(f"{URL_ENV} and {TOKEN_ENV} must be set")
    client = httpx.AsyncClient(
        base_url=url, headers={"Authorization": f"Bearer {token}"}, timeout=REQUEST_TIMEOUT_S
    )
    try:
        build_server(client).run()
    finally:
        asyncio.run(client.aclose())


if __name__ == "__main__":
    main()
