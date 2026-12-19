import asyncio
from types import SimpleNamespace

import httpcore
import pytest
from telegram.error import TimedOut

from geco_bot import main

FAILED_CONNECTS_BEFORE_SUCCESS = 1
TOTAL_TRIES = 4
POOL_SIZE = 256
SHORT_READ_TIMEOUT = 0.3
OK_RESPONSE = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}"


def app_request():
    app = main.build_app("000000:TEST_TOKEN", SimpleNamespace())
    return app.bot._request[1]


class FlakyBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, real, failures):
        self.real = real
        self.failures = failures
        self.connects = 0

    async def connect_tcp(self, *args, **kwargs):
        self.connects += 1
        if self.connects <= self.failures:
            raise httpcore.ConnectTimeout("fake connect timeout")
        return await self.real.connect_tcp(*args, **kwargs)

    async def sleep(self, seconds):
        await asyncio.sleep(0)


def flaky(request, failures):
    pool = request._client._transport._pool
    backend = FlakyBackend(pool._network_backend, failures)
    pool._network_backend = backend
    return backend


class LocalServer:
    def __init__(self, respond):
        self.respond = respond
        self.requests = 0
        self.server = None

    async def handle(self, reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        self.requests += 1
        if self.respond:
            writer.write(OK_RESPONSE)
            await writer.drain()
            writer.close()
        else:
            await asyncio.sleep(5)

    async def __aenter__(self):
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        self.url = f"http://127.0.0.1:{self.server.sockets[0].getsockname()[1]}/x"
        return self

    async def __aexit__(self, *exc):
        self.server.close()


def test_one_failed_connect_then_success_delivers_exactly_once():
    async def scenario():
        request = app_request()
        backend = flaky(request, FAILED_CONNECTS_BEFORE_SUCCESS)
        await request.initialize()
        try:
            async with LocalServer(respond=True) as server:
                status, _ = await request.do_request(server.url, "POST")
            return status, backend.connects, server.requests
        finally:
            await request.shutdown()

    status, connects, delivered = asyncio.run(scenario())
    assert status == 200
    assert connects == FAILED_CONNECTS_BEFORE_SUCCESS + 1
    assert delivered == 1


def test_every_connect_failing_raises_timed_out_after_four_tries():
    async def scenario():
        request = app_request()
        backend = flaky(request, 100)
        await request.initialize()
        try:
            with pytest.raises(TimedOut):
                await request.do_request("http://127.0.0.1:9/x", "POST")
            return backend.connects
        finally:
            await request.shutdown()

    assert asyncio.run(scenario()) == TOTAL_TRIES


def test_read_timeout_is_sent_once_and_not_retried():
    async def scenario():
        request = app_request()
        backend = flaky(request, 0)
        await request.initialize()
        try:
            async with LocalServer(respond=False) as server:
                with pytest.raises(TimedOut):
                    await request.do_request(server.url, "POST", read_timeout=SHORT_READ_TIMEOUT)
            return backend.connects, server.requests
        finally:
            await request.shutdown()

    connects, delivered = asyncio.run(scenario())
    assert connects == 1
    assert delivered == 1


def test_pool_limit_is_256_on_the_app_request():
    request = app_request()
    pool = request._client._transport._pool
    assert pool._max_connections == POOL_SIZE
    assert pool._retries == main.TELEGRAM_CONNECT_RETRIES


def test_getupdates_request_keeps_the_library_default():
    app = main.build_app("000000:TEST_TOKEN", SimpleNamespace())
    assert app.bot._request[0] is not app.bot._request[1]
    assert app.bot._request[0]._client._transport._pool._retries == 0
