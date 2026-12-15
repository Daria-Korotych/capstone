import httpx

from kv.obs.logs import TRACE_HEADER, trace_id
from kv.settings import Settings

# Kept above the benchmark's idle gaps so pooled connections survive between bursts.
KEEPALIVE_EXPIRY_S = 60.0


async def propagate_trace(request: httpx.Request) -> None:
    """Request hook: forwards the current trace id unless the caller already set one."""
    current = trace_id.get(None)
    if current and TRACE_HEADER not in request.headers:
        request.headers[TRACE_HEADER] = current


def internal_client(settings: Settings) -> httpx.AsyncClient:
    """Client for replica-to-replica and coordinator-to-replica calls.

    Every in-flight request fits in the pool and idle connections stay open, so connections are
    reused instead of closed and reopened (each close leaves a conntrack entry in TIME_WAIT).
    """
    timeout = httpx.Timeout(settings.read_timeout_s, connect=settings.connect_timeout_s)
    limits = httpx.Limits(
        max_connections=settings.http_pool_size,
        max_keepalive_connections=settings.http_pool_size,
        keepalive_expiry=KEEPALIVE_EXPIRY_S,
    )
    return httpx.AsyncClient(
        timeout=timeout, limits=limits, event_hooks={"request": [propagate_trace]}
    )
