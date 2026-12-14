"""HTTP fetcher for mx-transcription: turn one URL into one capped media stream.

    FETCH_API_KEY=... python -m mx_fetcher_yt_dlp.server --port 8192

- `GET /health`: unauthenticated, for container health checks.
- `POST /v1/fetch`: bearer `FETCH_API_KEY`; JSON `{url, max_bytes, max_duration_seconds}`;
  streams media with `x-filename`, `x-content-type`, `x-duration-seconds` headers, or a
  JSON `{"code": ...}` error (see README).

The address guard is installed at startup so every socket this process opens is
checked at connect time. Knows nothing about Temporal, PostgreSQL, job records, MCP
or mx-knowledge. Auth and shape follow the faster-whisper engine server.
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import logging
import os
from collections.abc import AsyncIterator
from typing import Any, Protocol

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse, StreamingResponse

from mx_fetcher_yt_dlp.backend import FetchError, MediaHead, YtDlpBackend
from mx_fetcher_yt_dlp.guard import install_guard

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


class MediaSource(Protocol):
    def open(
        self, url: str, *, max_bytes: int, max_duration_seconds: float
    ) -> tuple[MediaHead, Any]: ...


def _check_auth(api_key: str | None, request: Request) -> None:
    if not api_key:
        return
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(
        token.strip().encode(), api_key.encode()
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing or invalid fetch API key")


def _error(exc: FetchError) -> JSONResponse:
    code = exc.code if exc.code in _ERROR_STATUS else "unavailable"
    return JSONResponse({"code": code, "detail": str(exc)}, status_code=_ERROR_STATUS[code])


def _bad_request(detail: str) -> JSONResponse:
    return JSONResponse({"code": "unsupported_url", "detail": detail}, status_code=415)


def create_app(
    backend: MediaSource, *, api_key: str | None, timeout_sec: float = 1800.0
) -> FastAPI:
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
        url = body.get("url")
        max_bytes = body.get("max_bytes")
        max_duration = body.get("max_duration_seconds")
        if not isinstance(url, str) or not url:
            return _bad_request("url required")
        if not isinstance(max_bytes, int) or max_bytes <= 0:
            return _bad_request("max_bytes required")
        if not isinstance(max_duration, (int, float)) or max_duration <= 0:
            return _bad_request("max_duration_seconds required")
        try:
            head, stream = await asyncio.to_thread(
                backend.open, url, max_bytes=max_bytes, max_duration_seconds=float(max_duration)
            )
        except FetchError as exc:
            return _error(exc)
        headers = {"x-filename": head.filename, "x-content-type": head.content_type}
        if head.duration_seconds is not None:
            headers["x-duration-seconds"] = str(head.duration_seconds)
        return StreamingResponse(_iter(stream), media_type=head.content_type, headers=headers)

    return app


async def _iter(stream: Any) -> AsyncIterator[bytes]:
    """Bridge a blocking iterator to async, checking the wall clock each chunk."""
    loop = asyncio.get_running_loop()
    iterator = iter(stream)
    sentinel = object()

    def next_chunk() -> Any:
        try:
            return next(iterator)
        except StopIteration:
            return sentinel

    while True:
        chunk = await loop.run_in_executor(None, next_chunk)
        if chunk is sentinel:
            return
        yield chunk


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="mx-transcription yt-dlp fetcher")
    parser.add_argument("--host", default=os.environ.get("FETCHER_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("FETCHER_PORT", "8192")))
    args = parser.parse_args()
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    allow_private = (os.environ.get("FETCHER_ALLOW_PRIVATE") or "").lower() in ("1", "true", "yes")
    install_guard(allow_private=allow_private)
    if allow_private:
        logger.warning("FETCHER_ALLOW_PRIVATE is set: the address guard is DISABLED (tests only)")
    api_key = os.environ.get("FETCH_API_KEY") or None
    if api_key is None:
        logger.warning("FETCH_API_KEY is not set: /v1/* is unauthenticated")
    timeout_sec = float(os.environ.get("FETCH_TIMEOUT_SEC", "1800"))
    app = create_app(YtDlpBackend(timeout_sec), api_key=api_key, timeout_sec=timeout_sec)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
