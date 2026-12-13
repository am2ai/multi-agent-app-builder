"""Offline checks for provider deadlines and limits before JSON decoding."""

import asyncio
import os
from threading import Event

import httpx
import pytest

from capstone import provider_http, web_work
from capstone.local_smoke import verify_local_model
from capstone.providers import create_provider, discover_models
from capstone.web_work import WebWork
from test_providers import mock_http


class Body(httpx.AsyncByteStream):
    def __init__(self, *chunks):
        self.chunks = chunks
        self.closed = False
        self.read = 0

    async def __aiter__(self):
        for chunk in self.chunks:
            self.read += 1
            yield chunk

    async def aclose(self):
        self.closed = True


@pytest.mark.parametrize("operation", ["chat", "catalog", "metadata"])
@pytest.mark.parametrize("status", [200, 500])
def test_size_cap_stops_reading_even_without_content_length(monkeypatch, operation, status):
    monkeypatch.setattr(os, "environ", {})
    monkeypatch.setattr(provider_http, "MAX_RESPONSE_BYTES", 8)
    body = Body(b"12345678", b"9", b"never needed")

    def respond(_, request):
        assert request.headers["accept-encoding"] == "identity"
        return httpx.Response(status, stream=body)

    mock_http(monkeypatch, respond)
    expected = "Cannot confirm" if operation == "metadata" else "2 MiB limit"
    with pytest.raises(ValueError, match=expected):
        if operation == "chat":
            with create_provider("local", "fixture") as complete:
                complete("QA", "Review", [])
        elif operation == "catalog":
            discover_models("local")
        else:
            verify_local_model("ollama", "fixture", "http://127.0.0.1:11434/v1")
    assert body.closed and body.read == 2


def test_rejects_compressed_body_before_decompression(monkeypatch):
    monkeypatch.setattr(os, "environ", {})
    body = Body(b"unread")
    mock_http(monkeypatch, lambda *_: httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=body))
    with pytest.raises(ValueError, match="uncompressed"):
        discover_models("local")
    assert body.closed and not body.read


@pytest.mark.parametrize("length,expected", [
    ("9", "2 MiB limit"), ("9" * 5000, "2 MiB limit"), ("-1", "invalid Content-Length"),
    ("", "invalid Content-Length"), ("1, 2", "invalid Content-Length"),
])
def test_rejects_declared_length_before_reading(monkeypatch, length, expected):
    monkeypatch.setattr(os, "environ", {})
    monkeypatch.setattr(provider_http, "MAX_RESPONSE_BYTES", 8)
    body = Body(b"unread")
    mock_http(monkeypatch, lambda *_: httpx.Response(200, headers={"Content-Length": length}, stream=body))
    with pytest.raises(ValueError, match=expected):
        discover_models("local")
    assert body.closed and not body.read


def test_small_declared_length_does_not_skip_stream_limit(monkeypatch):
    monkeypatch.setattr(os, "environ", {})
    monkeypatch.setattr(provider_http, "MAX_RESPONSE_BYTES", 8)
    body = Body(b"12345678", b"9", b"never needed")
    mock_http(monkeypatch, lambda *_: httpx.Response(200, headers={"Content-Length": "4"}, stream=body))
    with pytest.raises(ValueError, match="2 MiB limit"):
        discover_models("local")
    assert body.closed and body.read == 2


def test_stream_at_limit_is_accepted(monkeypatch):
    monkeypatch.setattr(os, "environ", {})
    data = b'{"data":[{"id":"fixture"}]}'
    monkeypatch.setattr(provider_http, "MAX_RESPONSE_BYTES", len(data))
    body = Body(data[:5], data[5:])
    headers = {"Content-Type": "application/json", "Content-Length": str(len(data))}
    mock_http(monkeypatch, lambda *_: httpx.Response(200, headers=headers, stream=body))
    assert discover_models("local") == ["fixture"]
    assert body.closed


@pytest.mark.parametrize("phase", ["headers", "body"])
@pytest.mark.parametrize("reason", ["timeout", "stop", "disconnect"])
def test_interrupts_active_http_and_releases_worker(monkeypatch, phase, reason):
    monkeypatch.setattr(os, "environ", {})
    entered = Event()
    cancelled = Event()
    original = provider_http.asyncio.timeout

    def deadline(seconds):
        assert seconds == 300.0
        return original(1.0)

    async def wait_for_data():
        entered.set()
        try:
            await asyncio.sleep(20)
        finally:
            cancelled.set()

    class SlowBody(Body):
        async def __aiter__(self):
            entered.set()
            try:
                for _ in range(200):
                    yield b" "
                    await asyncio.sleep(0.05)
            finally:
                cancelled.set()

    body = SlowBody()

    async def respond(_, request):
        if phase == "headers":
            await wait_for_data()
        return httpx.Response(200, stream=body)

    now = 0.0
    if reason == "timeout":
        monkeypatch.setattr(provider_http.asyncio, "timeout", deadline)
    elif reason == "disconnect":
        monkeypatch.setattr(web_work, "monotonic", lambda: now)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    work = WebWork()
    if reason == "disconnect":
        work.heartbeat()
    work.start(create_provider, "local", "fixture", "Build a counter")
    assert entered.wait(8)
    if reason == "stop":
        assert work.request_stop()
    elif reason == "disconnect":
        now += web_work._SESSION_TIMEOUT + 1
    work._thread.join(5)
    assert cancelled.is_set() and work.finished
    assert phase == "headers" or body.closed
    assert not work.error and work.calls == 1
    if reason == "timeout":
        assert not work.stop_requested and not work.stopped
        assert work.result.status == "failed" and "timed out" in work.result.error
    else:
        assert work.stop_requested and work.stopped and work.result.status == "stopped"
