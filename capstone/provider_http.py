"""Bound JSON responses before either httpx or the SDK can buffer and parse them."""

import asyncio
from contextlib import contextmanager, suppress
from contextvars import ContextVar

import httpx
import openai


MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_STOP_CHECK = ContextVar("provider_stop_check", default=None)


@contextmanager
def cancel_provider_on(should_stop):
    """Scope cancellation to this worker without changing provider call signatures."""
    token = _STOP_CHECK.set(should_stop)
    try:
        yield
    finally:
        _STOP_CHECK.reset(token)


class ResponseRejected(openai.OpenAIError):
    """Keep the SDK from wrapping a body limit as a connection failure."""


class ProviderTransport(httpx.BaseTransport):
    def handle_request(self, request: httpx.Request) -> httpx.Response:
        # Keep the synchronous provider API. Async I/O lets us cancel a slow
        # header or body read without leaving another worker thread behind.
        try:
            return asyncio.run(self._request(request))
        except TimeoutError:
            raise httpx.ReadTimeout("Provider deadline exceeded.", request=request) from None

    async def _request(self, request: httpx.Request) -> httpx.Response:
        should_stop = _STOP_CHECK.get()
        if should_stop is None:
            return await self._receive(request)

        receive = asyncio.create_task(self._receive(request))
        try:
            while not should_stop():
                done, _ = await asyncio.wait((receive,), timeout=0.1)
                if done:
                    return receive.result()
            raise ResponseRejected("The provider request was stopped.")
        finally:
            if not receive.done():
                receive.cancel()
                with suppress(asyncio.CancelledError):
                    await receive

    async def _receive(self, request: httpx.Request) -> httpx.Response:
        # Our requests are buffered JSON or empty GETs. Ask for plain bytes
        # so a compressed body cannot expand past the cap during decoding.
        request.headers["Accept-Encoding"] = "identity"
        async with asyncio.timeout(request.extensions["timeout"]["read"]):
            async with httpx.AsyncHTTPTransport(trust_env=False) as transport:
                response = await transport.handle_async_request(request)
                try:
                    if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
                        raise ResponseRejected("The provider must return an uncompressed response.")
                    length = response.headers.get("content-length")
                    if length is not None:
                        length = length.strip(" \t")
                        if not length.isascii() or not length.isdecimal():
                            raise ResponseRejected("The provider returned an invalid Content-Length.")
                        # Bound conversion even for a very long numeric field.
                        length = length.lstrip("0") or "0"
                        if len(length) > len(str(MAX_RESPONSE_BYTES)) or int(length) > MAX_RESPONSE_BYTES:
                            raise ResponseRejected("The provider response exceeds the 2 MiB limit.")
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                            raise ResponseRejected("The provider response exceeds the 2 MiB limit.")
                        body.extend(chunk)
                    return httpx.Response(response.status_code, headers=response.headers, content=bytes(body))
                finally:
                    await response.aclose()
