"""HTTP fetcher for mx-transcription: turn one URL into one capped media stream.

    FETCH_API_KEY=... python -m mx_fetcher_yt_dlp.server --port 8192

- `GET /health`: unauthenticated, for container health checks.
- `POST /v1/fetch`: bearer `FETCH_API_KEY`; JSON `{url, max_bytes, max_duration_seconds}`;
  streams media with `x-filename`, `x-content-type`, `x-duration-seconds` headers, or a
  JSON `{"code": ..., "detail": ...}` error (see README).

The address guard is installed at startup so every socket this process opens is
checked at connect time. Knows nothing about Temporal, PostgreSQL, job records, MCP
or mx-knowledge. Auth and shape follow the faster-whisper engine server.
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import logging
import math
import os
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.responses import Response
from starlette.types import Receive, Scope, Send

from mx_fetcher_yt_dlp.backend import FetchError, MediaHead
from mx_fetcher_yt_dlp.process import fetch_process

logger = logging.getLogger(__name__)

SERVICE_NAME = "yt-dlp-fetcher"

_ERROR_STATUS: dict[str, int] = {
    "unsupported_url": status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
    "unavailable": status.HTTP_404_NOT_FOUND,
    "refused_address": status.HTTP_403_FORBIDDEN,
    "too_large": status.HTTP_413_CONTENT_TOO_LARGE,
    "too_long": status.HTTP_413_CONTENT_TOO_LARGE,
    "live_stream": status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
    "timeout": status.HTTP_504_GATEWAY_TIMEOUT,
}


# Every `refused_address` response carries only this: the guard's own text names the
# address, which must never leave the fetcher (issue #7, R5). The log keeps the original.
REFUSED_DETAIL = "the URL leads to an address or scheme the fetcher refuses"

FetchStream = AbstractAsyncContextManager[tuple[MediaHead, AsyncIterator[bytes]]]
OpenFetch = Callable[[dict[str, Any]], FetchStream]


class FetchResponse(Response):
    def __init__(self, stream: FetchStream) -> None:
        super().__init__()
        self.stream = stream

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_stream() -> None:
            started = False
            try:
                async with self.stream as (head, chunks):
                    headers = {"x-filename": head.filename, "x-content-type": head.content_type}
                    if head.duration_seconds is not None:
                        headers["x-duration-seconds"] = str(head.duration_seconds)
                    response = StreamingResponse(
                        chunks, media_type=head.content_type, headers=headers
                    )
                    started = True
                    await response.stream_response(send)
            except FetchError as exc:
                if started:
                    raise
                await _error(exc)(scope, receive, send)

        async def watch_disconnect() -> None:
            while (await receive())["type"] != "http.disconnect":
                pass

        streaming = asyncio.create_task(send_stream())
        disconnected = asyncio.create_task(watch_disconnect())
        try:
            await asyncio.wait((streaming, disconnected), return_when=asyncio.FIRST_COMPLETED)
            if streaming.done():
                streaming.result()
        finally:
            streaming.cancel()
            disconnected.cancel()
            await asyncio.gather(streaming, disconnected, return_exceptions=True)


def _check_auth(api_key: str | None, request: Request) -> None:
    if not api_key:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "fetch API key is not configured")
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(
        token.strip().encode(), api_key.encode()
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing or invalid fetch API key")


def _error(exc: FetchError) -> JSONResponse:
    code = exc.code if exc.code in _ERROR_STATUS else "unavailable"
    logger.warning("fetch failed: %s (%s)", exc.code, exc)  # as raised, before mapping
    detail = REFUSED_DETAIL if code == "refused_address" else str(exc)
    return JSONResponse({"code": code, "detail": detail}, status_code=_ERROR_STATUS[code])


def _bad_request(detail: str) -> JSONResponse:
    return JSONResponse({"code": "unsupported_url", "detail": detail}, status_code=415)


def create_app(open_fetch: OpenFetch, *, api_key: str | None) -> FastAPI:
    app = FastAPI(title="mx-fetcher-yt-dlp", version="0.1.0")

    @app.exception_handler(FetchError)
    async def _fetch_error(request: Request, exc: FetchError) -> JSONResponse:
        return _error(exc)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": SERVICE_NAME}

    @app.post("/v1/fetch")
    async def fetch(request: Request) -> Any:
        try:
            _check_auth(api_key, request)
            body = await request.json()
        except HTTPException:
            raise
        except Exception:
            return _bad_request("invalid JSON body")
        if not isinstance(body, dict):
            return _bad_request("expected a JSON object")
        url = body.get("url")
        max_bytes = body.get("max_bytes")
        max_duration = body.get("max_duration_seconds")
        if not isinstance(url, str) or not url:
            return _bad_request("url required")
        if type(max_bytes) is not int or max_bytes <= 0:
            return _bad_request("max_bytes required")
        if (
            not isinstance(max_duration, (int, float))
            or isinstance(max_duration, bool)
            or not 0 < max_duration < math.inf
        ):
            return _bad_request("max_duration_seconds required")
        return FetchResponse(
            open_fetch(
                {
                    "url": url,
                    "max_bytes": max_bytes,
                    "max_duration_seconds": float(max_duration),
                }
            )
        )

    return app


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="mx-transcription yt-dlp fetcher")
    parser.add_argument("--host", default=os.environ.get("FETCHER_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("FETCHER_PORT", "8192")))
    args = parser.parse_args()
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    allow_private = (os.environ.get("FETCHER_ALLOW_PRIVATE") or "").lower() in ("1", "true", "yes")
    if allow_private:
        logger.warning("FETCHER_ALLOW_PRIVATE is set: the address guard is DISABLED (tests only)")
    api_key = os.environ.get("FETCH_API_KEY") or None
    if api_key is None:
        logger.warning("FETCH_API_KEY is not set: /v1/fetch is disabled")
    timeout_sec = float(os.environ.get("FETCH_TIMEOUT_SEC", "1800"))
    if not math.isfinite(timeout_sec) or timeout_sec <= 0:
        parser.error("FETCH_TIMEOUT_SEC must be finite and positive")

    def open_fetch(request: dict[str, Any]) -> FetchStream:
        return fetch_process(request, timeout_sec, allow_private)

    app = create_app(open_fetch, api_key=api_key)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
