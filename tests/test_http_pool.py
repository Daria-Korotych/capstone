import asyncio

import pytest

from kv.http import internal_client
from kv.settings import DEFAULT_HTTP_POOL_SIZE, load_settings

EXPECTED_POOL_SIZE = 128
CUSTOM_POOL_SIZE = 32
# More than httpx's default of 20 idle connections, fewer than the pool.
CONCURRENT_REQUESTS = 30
SERVER_DELAY_S = 0.2
RESPONSE = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"


def test_http_pool_size_setting():
    assert load_settings({"KV_ROLE": "shard"}).http_pool_size == EXPECTED_POOL_SIZE
    assert DEFAULT_HTTP_POOL_SIZE == EXPECTED_POOL_SIZE
    custom = load_settings({"KV_ROLE": "shard", "KV_HTTP_POOL_SIZE": str(CUSTOM_POOL_SIZE)})
    assert custom.http_pool_size == CUSTOM_POOL_SIZE
    with pytest.raises(ValueError, match="KV_HTTP_POOL_SIZE"):
        load_settings({"KV_ROLE": "shard", "KV_HTTP_POOL_SIZE": "0"})


async def test_internal_client_reuses_connections():
    accepted = 0

    async def serve(reader, writer):
        nonlocal accepted
        accepted += 1
        try:
            while await reader.readuntil(b"\r\n\r\n"):
                await asyncio.sleep(SERVER_DELAY_S)
                writer.write(RESPONSE)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/"
    settings = load_settings({"KV_ROLE": "shard", "KV_HTTP_POOL_SIZE": str(CUSTOM_POOL_SIZE)})
    try:
        async with internal_client(settings) as client:

            async def wave() -> None:
                await asyncio.gather(*(client.get(url) for _ in range(CONCURRENT_REQUESTS)))

            await wave()
            after_first = accepted
            await wave()
    finally:
        server.close()
    assert after_first <= CONCURRENT_REQUESTS
    assert accepted == after_first
