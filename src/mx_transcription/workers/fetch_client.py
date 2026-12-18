"""HTTP client for the fetcher service (the core's only URL-fetch path).

Follows the `transcription/registry.py` pattern: the transport is injectable so tests
run against an in-process fake fetcher with no network, and the client is async so
fetching never blocks the worker's event loop (the cpu worker also hosts workflows, so a
blocking read would stall every other activity and heartbeat — M7). `yt-dlp` is not a
core dependency and is never imported here — this module only speaks the fetcher's
documented HTTP contract (fetchers/yt-dlp/README.md).

`FetchFailure.job_code` is already a core job error code: the fetcher's codes map onto
them here, once, so activities and the workflow never learn the fetcher's vocabulary.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any

import httpx

logger = logging.getLogger(__name__)

CHUNK_SIZE = 64 * 1024
_DETAIL_MAX = 300  # the fetcher's detail goes into the job error; keep it bounded
# fetcher code -> (job error code, retryable)
_CODE_MAP: dict[str, tuple[str, bool]] = {
    "unsupported_url": ("media_unavailable", False),
    "unavailable": ("media_unavailable", False),
    "refused_address": ("media_unavailable", False),
    "live_stream": ("media_unavailable", False),
    "too_large": ("media_too_large", False),
    "too_long": ("media_too_long", False),
    "timeout": ("media_unavailable", True),
}


class FetchFailure(Exception):
    """A fetch that cannot continue, carrying the job error code to record."""

    def __init__(self, job_code: str, detail: str, *, retryable: bool = False) -> None:
        super().__init__(detail)
        self.job_code = job_code
        self.retryable = retryable


@dataclass(frozen=True)
class FetchHead:
    filename: str
    content_type: str | None
    duration_seconds: float | None


def _retryable(detail: str) -> FetchFailure:
    return FetchFailure("media_unavailable", detail, retryable=True)


class FetchClient:
    def __init__(
        self,
        base_url: str,
        api_key: str | None,
        *,
        timeout_sec: float = 1800.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            transport=transport,
            headers=headers,
            timeout=httpx.Timeout(timeout_sec, connect=10.0),
        )

    async def close(self) -> None:
        await self._client.aclose()

    @asynccontextmanager
    async def stream(
        self, url: str, *, max_bytes: int, max_duration_seconds: float
    ) -> AsyncIterator[tuple[FetchHead, AsyncIterator[bytes]]]:
        """Open the fetch; yields headers and a byte iterator that stays valid in-context.

        Fully async: entering the context waits on the fetcher's response headers without
        blocking the event loop, so the activity's heartbeat keeps beating through a slow
        first byte.
        """
        request_body: dict[str, Any] = {
            "url": url,
            "max_bytes": max_bytes,
            "max_duration_seconds": max_duration_seconds,
        }
        try:
            async with self._client.stream(
                "POST", f"{self._base_url}/v1/fetch", json=request_body
            ) as response:
                if response.status_code != 200:
                    raise await self._failure(response)
                duration = response.headers.get("x-duration-seconds")
                head = FetchHead(
                    filename=response.headers.get("x-filename") or "media",
                    content_type=response.headers.get("x-content-type"),
                    duration_seconds=float(duration) if duration else None,
                )
                yield head, response.aiter_bytes(chunk_size=CHUNK_SIZE)
        except httpx.HTTPError as exc:  # transport-level: retry a bounded number of times
            raise _retryable(f"fetcher unreachable ({type(exc).__name__})") from exc

    async def _failure(self, response: httpx.Response) -> FetchFailure:
        code = detail = ""
        with suppress(Exception):
            body = json.loads(await response.aread())
            code = str(body.get("code") or "")
            detail = str(body.get("detail") or "")[:_DETAIL_MAX]
        if response.status_code >= 500 and code not in _CODE_MAP:
            return _retryable(f"fetcher returned {response.status_code}")
        job_code, retryable = _CODE_MAP.get(code, ("media_unavailable", False))
        reason = code or str(response.status_code)
        if code in _CODE_MAP and detail and detail != code:  # only a fetch failure's cause
            reason = f"{reason}: {detail}"
        return FetchFailure(job_code, f"fetcher refused the URL ({reason})", retryable=retryable)
