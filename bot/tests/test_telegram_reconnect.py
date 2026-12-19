import asyncio
from types import SimpleNamespace

import httpx
import pytest
from telegram.error import NetworkError, TimedOut
from telegram.ext import Application

from geco_bot import main

TOTAL_TRIES = 4
POOL_SIZE = 256
SHORT_READ_TIMEOUT = 0.3
PROXY_URL = "http://127.0.0.1:9"
PROXY_VARIABLES = ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy")
NO_WAITS = (0, 0, 0)
OK_RESPONSE = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}"


def app_request():
    app = main.build_app("000000:TEST_TOKEN", SimpleNamespace())
    return app.bot._request[1]


def library_request():
    return Application.builder().token("000000:TEST_TOKEN").build().bot._request[1]


@pytest.fixture(autouse=True)
def no_real_waits(monkeypatch):
    monkeypatch.setattr(main, "TELEGRAM_RETRY_WAITS", NO_WAITS)


class FakeTransport:
    def __init__(self, monkeypatch, errors):
        self.errors = list(errors)
        self.calls = 0
        fake = self

        async def handle(transport, request):
            fake.calls += 1
            if fake.errors:
                raise fake.errors.pop(0)("fake", request=request)
            return httpx.Response(200, content=b"{}")

        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)


async def send(request):
    await request.initialize()
    try:
        return await request.do_request("http://127.0.0.1:9/x", "POST")
    finally:
        await request.shutdown()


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
        await request.initialize()
        try:
            async with LocalServer(respond=True) as server:
                status, _ = await request.do_request(server.url, "POST")
            return status, server.requests
        finally:
            await request.shutdown()

    status, delivered = asyncio.run(scenario())
    assert status == 200
    assert delivered == 1


@pytest.mark.parametrize("error", [httpx.ConnectTimeout, httpx.ConnectError])
def test_a_failed_connect_is_retried_then_delivered(monkeypatch, error):
    fake = FakeTransport(monkeypatch, [error])
    status, _ = asyncio.run(send(app_request()))
    assert status == 200
    assert fake.calls == 2


def test_every_connect_failing_raises_timed_out_after_four_tries(monkeypatch):
    fake = FakeTransport(monkeypatch, [httpx.ConnectTimeout] * 100)
    with pytest.raises(TimedOut):
        asyncio.run(send(app_request()))
    assert fake.calls == TOTAL_TRIES


def test_final_error_keeps_connect_timeout_cause_so_it_counts_as_not_sent(monkeypatch):
    FakeTransport(monkeypatch, [httpx.ConnectTimeout] * 100)
    with pytest.raises(TimedOut) as caught:
        asyncio.run(send(app_request()))
    assert isinstance(caught.value.__cause__, httpx.ConnectTimeout)
    assert main._may_have_reached_buyer(caught.value) is False


def test_waits_between_tries_are_0_half_and_one_second(monkeypatch):
    slept = []

    async def record(seconds):
        slept.append(seconds)

    monkeypatch.undo()
    monkeypatch.setattr(main.asyncio, "sleep", record)
    FakeTransport(monkeypatch, [httpx.ConnectTimeout] * 100)
    with pytest.raises(TimedOut):
        asyncio.run(send(app_request()))
    assert slept == [0, 0.5, 1]


@pytest.mark.parametrize("error", [httpx.WriteTimeout, httpx.PoolTimeout, httpx.ReadTimeout])
def test_a_timeout_after_connecting_or_waiting_for_the_pool_is_sent_once(monkeypatch, error):
    fake = FakeTransport(monkeypatch, [error] * 100)
    with pytest.raises(TimedOut):
        asyncio.run(send(app_request()))
    assert fake.calls == 1


def test_a_connection_dropped_after_the_request_was_sent_is_sent_once(monkeypatch):
    fake = FakeTransport(monkeypatch, [httpx.RemoteProtocolError] * 100)
    with pytest.raises(NetworkError) as caught:
        asyncio.run(send(app_request()))
    assert isinstance(caught.value.__cause__, httpx.RemoteProtocolError)
    assert fake.calls == 1


def test_read_timeout_is_sent_once_and_not_retried():
    async def scenario():
        request = app_request()
        await request.initialize()
        try:
            async with LocalServer(respond=False) as server:
                with pytest.raises(TimedOut):
                    await request.do_request(server.url, "POST", read_timeout=SHORT_READ_TIMEOUT)
            return server.requests
        finally:
            await request.shutdown()

    assert asyncio.run(scenario()) == 1


def test_send_request_has_the_same_proxy_mounts_as_the_library_default(monkeypatch):
    for name in PROXY_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", PROXY_URL)
    ours = [pattern.pattern for pattern in app_request()._client._mounts]
    library = [pattern.pattern for pattern in library_request()._client._mounts]
    assert library
    assert ours == library


def test_send_timeouts_equal_the_library_default():
    assert app_request()._client.timeout == library_request()._client.timeout


def test_pool_limit_is_256_on_the_app_request():
    assert app_request()._client._transport._pool._max_connections == POOL_SIZE


def test_getupdates_request_keeps_the_library_default():
    app = main.build_app("000000:TEST_TOKEN", SimpleNamespace())
    assert app.bot._request[0] is not app.bot._request[1]
    assert not isinstance(app.bot._request[0], main.RetryingRequest)
