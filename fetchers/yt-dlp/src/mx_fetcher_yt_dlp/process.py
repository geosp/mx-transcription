"""Run each blocking yt-dlp extraction and download in a deadline-bound process group."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict
from typing import Any

from mx_fetcher_yt_dlp.backend import FetchError, MediaHead, YtDlpBackend
from mx_fetcher_yt_dlp.guard import install_guard

logger = logging.getLogger("mx_fetcher_yt_dlp.process")  # not `__main__` under `-m`


def _configure_logging() -> None:
    """Send this package's records to stderr, which the server process passes on.

    Stdout carries the media, so nothing may log there. Only `mx_fetcher_yt_dlp` gets the
    handler: at DEBUG, urllib3 would log each media request's signed query (issue #7, D1).
    """
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(levelname)s:%(name)s:%(message)s"))
    package = logging.getLogger("mx_fetcher_yt_dlp")
    package.addHandler(handler)
    package.setLevel(os.environ.get("LOG_LEVEL", "INFO"))  # parsed as server.main does
    package.propagate = False


def _run() -> None:
    _configure_logging()
    request = json.load(sys.stdin)
    allow_private = request.pop("allow_private")
    install_guard(allow_private=allow_private)
    backend = YtDlpBackend(request.pop("timeout_sec"), allow_private=allow_private)
    try:
        head, chunks = backend.open(**request)
    except FetchError as exc:
        print(json.dumps({"code": exc.code, "detail": str(exc)}), flush=True)
        return
    print(json.dumps(asdict(head)), flush=True)
    try:
        for chunk in chunks:
            sys.stdout.buffer.write(chunk)
    except FetchError as exc:
        # A traceback would print the chained yt-dlp text, which can hold a signed URL (R11).
        # The parent sees any nonzero exit after the headers as a stream that stopped short.
        logger.warning("fetch failed after streaming started: %s (%s)", exc.code, exc)
        sys.exit(1)


@asynccontextmanager
async def fetch_process(
    request: dict[str, Any], timeout_sec: float, allow_private: bool
) -> AsyncIterator[tuple[MediaHead, AsyncIterator[bytes]]]:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "mx_fetcher_yt_dlp.process",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        start_new_session=True,
        env={k: v for k, v in os.environ.items() if k != "FETCH_API_KEY"},
    )
    assert process.stdin is not None and process.stdout is not None
    output = process.stdout

    def stop() -> None:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)

    expired = False

    def expire() -> None:
        nonlocal expired
        expired = True
        stop()

    timer = asyncio.get_running_loop().call_later(timeout_sec, expire)
    try:
        process.stdin.write(
            json.dumps(
                {**request, "timeout_sec": timeout_sec, "allow_private": allow_private}
            ).encode()
        )
        await process.stdin.drain()
        process.stdin.close()
        line = await output.readline()
        if expired:
            raise FetchError("timeout", "fetch deadline exceeded")
        if not line:
            raise RuntimeError("fetch subprocess exited before sending headers")
        metadata = json.loads(line)
        if "code" in metadata:
            raise FetchError(metadata["code"], str(metadata.get("detail") or ""))

        async def chunks() -> AsyncIterator[bytes]:
            while chunk := await output.read(64 * 1024):
                yield chunk
            if await process.wait() or expired:
                if expired:  # killed before the subprocess's own deadline check could log it
                    logger.warning(
                        "fetch failed after streaming started: timeout (fetch deadline exceeded)"
                    )
                raise RuntimeError("fetch subprocess stopped before completing the stream")

        yield MediaHead(**metadata), chunks()
    finally:
        timer.cancel()
        stop()
        # A subprocess writing to a full pipe can only be reaped once it is drained.
        while await output.read(64 * 1024):
            pass
        await process.wait()


if __name__ == "__main__":
    _run()
