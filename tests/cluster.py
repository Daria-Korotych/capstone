import httpx
from fastapi import FastAPI


def asgi_router(apps: dict[str, FastAPI]) -> httpx.AsyncClient:
    """One client that dispatches by `host:port` to the matching in-process ASGI app."""
    transports = {host: httpx.ASGITransport(app=app) for host, app in apps.items()}

    async def route(request: httpx.Request) -> httpx.Response:
        host = f"{request.url.host}:{request.url.port}"
        return await transports[host].handle_async_request(request)

    return httpx.AsyncClient(transport=httpx.MockTransport(route))
