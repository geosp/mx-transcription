"""Fake fetcher service speaking the fetchers/yt-dlp HTTP contract.

Injected as an `httpx.AsyncBaseTransport` on the core's async `FetchClient`, so URL-workflow
and activity tests run without any network.

The fake models the real `backend._stream`: it streams in 64 KiB chunks and, if a client
asks for a `max_bytes` the media exceeds, it aborts the body *mid-stream* (after the 200 +
headers are already sent). Over-serving the full body would let the core's own writer be
the one to trip and hide how a real over-cap download reaches the client as a truncated
stream, so the fake enforces the cap it was handed rather than ignoring it.
"""

from __future__ import annotations

import asyncio
import io
import json
import wave
from typing import Any

import httpx

URL = "http://fetcher.test"
KEY = "test-fetch-key"
CHUNK = 64 * 1024

_STATUS = {
    "unsupported_url": 415,
    "unavailable": 404,
    "refused_address": 403,
    "too_large": 413,
    "too_long": 413,
    "live_stream": 415,
    "timeout": 504,
}


def small_wav(seconds: float = 1.0, rate: int = 8000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))
    return buffer.getvalue()


class _MediaStream(httpx.AsyncByteStream):
    """Async body that aborts mid-stream once it would exceed the requested cap."""

    def __init__(self, media: bytes, max_bytes: int, delay: float | None) -> None:
        self._media = media
        self._max_bytes = max_bytes
        self._delay = delay

    async def __aiter__(self):
        sent = 0
        for offset in range(0, len(self._media), CHUNK):
            chunk = self._media[offset : offset + CHUNK]
            if sent + len(chunk) > self._max_bytes:
                raise httpx.ReadError("fake fetcher aborted an over-cap download")
            yield chunk
            sent += len(chunk)
            if self._delay:
                await asyncio.sleep(self._delay)


class FakeFetcher(httpx.AsyncBaseTransport):
    def __init__(self, media: bytes | None = None) -> None:
        self.media = media if media is not None else small_wav()
        self.filename = "clip.wav"
        self.content_type = "audio/wav"
        self.duration: float | None = 1.0
        self.code: str | None = None  # when set, every call fails with this fetcher code
        self.detail = "nope"  # the failure's detail, sent with `code`
        self.fail_times = 0  # transport-level outages before the next success
        self.chunk_delay: float | None = None  # set to stream slowly, for cancel tests
        self.calls: list[dict[str, Any]] = []

    @property
    def transport(self) -> FakeFetcher:
        # The fake is itself the injectable async transport.
        return self

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/fetch", request.url.path
        auth = request.headers.get("authorization", "")
        if auth != f"Bearer {KEY}":
            return httpx.Response(401, json={"code": "unavailable", "detail": "auth"})
        body = json.loads(request.content)
        self.calls.append(body)
        if self.fail_times > 0:
            self.fail_times -= 1
            raise httpx.ConnectError("fake fetcher outage", request=request)
        if self.code is not None:
            return httpx.Response(
                _STATUS[self.code], json={"code": self.code, "detail": self.detail}
            )
        headers = {"x-filename": self.filename}
        if self.content_type:
            headers["x-content-type"] = self.content_type
        if self.duration is not None:
            headers["x-duration-seconds"] = str(self.duration)
        max_bytes = int(body.get("max_bytes", 0)) or len(self.media)
        return httpx.Response(
            200, headers=headers, stream=_MediaStream(self.media, max_bytes, self.chunk_delay)
        )
