import os
import sys
from pathlib import Path

import httpx

from kv.opsmcp.server import (
    DEFAULT_PROPOSALS_DIR,
    GRAFANA_URL_ENV,
    PROM_URL_ENV,
    PROPOSALS_DIR_ENV,
    build_server,
)

# Optional: a read-only service account, for when anonymous Viewer is refused.
GRAFANA_TOKEN_ENV = "KV_GRAFANA_TOKEN"
REQUEST_TIMEOUT_S = 10.0


def main() -> None:
    prom_url, grafana_url = os.environ.get(PROM_URL_ENV), os.environ.get(GRAFANA_URL_ENV)
    if not prom_url or not grafana_url:
        sys.exit(f"{PROM_URL_ENV} and {GRAFANA_URL_ENV} must be set")
    token = os.environ.get(GRAFANA_TOKEN_ENV)
    grafana_headers = {"Authorization": f"Bearer {token}"} if token else {}
    proposals_dir = Path(os.environ.get(PROPOSALS_DIR_ENV) or DEFAULT_PROPOSALS_DIR).expanduser()
    prom = httpx.AsyncClient(base_url=prom_url, timeout=REQUEST_TIMEOUT_S)
    grafana = httpx.AsyncClient(
        base_url=grafana_url, headers=grafana_headers, timeout=REQUEST_TIMEOUT_S
    )
    build_server(prom, grafana, proposals_dir).run()  # run() owns the event loop


if __name__ == "__main__":
    main()
