"""Server-Sent Events for one job's progress.

Frames: `snapshot` (the current state, always first), `update` (each change), and
`deleted`. Each `snapshot`/`update` carries `id: <revision>`; the stream closes after a
terminal status. With no change for 15 s it sends a `: keepalive` comment and reconciles
the job against Temporal, so a job whose workflow died is reported as failed instead of
hanging the stream.

Reconnection: a client that loses the stream reconnects (browsers do so automatically,
after the `retry:` delay) and receives a fresh `snapshot` of the current state, so no
change is lost even if intermediate updates were missed. Polling `GET` on the job is the
equivalent without SSE.

mx-tts-engine follows MongoDB change streams (`document_event_stream`, 9374bcb);
PostgreSQL has none, so this polls the job row's `revision` once a second.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable

from mx_transcription.persistence.repositories import JobRecord, JobRepository

KEEPALIVE_SEC = 15.0
POLL_INTERVAL_SEC = 1.0
RETRY_MS = 3000


def sse_event(event: str, data: str, *, event_id: int | None = None) -> str:
    lines = "".join(f"data: {line}\n" for line in data.splitlines() or [""])
    prefix = f"id: {event_id}\n" if event_id is not None else ""
    return f"{prefix}event: {event}\n{lines}\n"


async def job_event_stream(
    jobs: JobRepository,
    job_id: str,
    *,
    render: Callable[[JobRecord], str],
    on_idle: Callable[[], Awaitable[None]] | None = None,
    poll_interval: float = POLL_INTERVAL_SEC,
    keepalive_sec: float = KEEPALIVE_SEC,
) -> AsyncIterator[str]:
    yield f"retry: {RETRY_MS}\n\n"
    job = await jobs.get(job_id)
    if job is None:
        yield sse_event("deleted", f'{{"id": "{job_id}"}}')
        return
    yield sse_event("snapshot", render(job), event_id=job.revision)
    if job.is_terminal:
        return
    revision = job.revision
    last_sent = time.monotonic()
    while True:
        await asyncio.sleep(poll_interval)
        current = await jobs.get(job_id)
        if current is None:
            yield sse_event("deleted", f'{{"id": "{job_id}"}}')
            return
        if current.revision != revision:
            revision = current.revision
            last_sent = time.monotonic()
            yield sse_event("update", render(current), event_id=current.revision)
            if current.is_terminal:
                return
        elif time.monotonic() - last_sent >= keepalive_sec:
            last_sent = time.monotonic()
            yield ": keepalive\n\n"
            if on_idle is not None:
                await on_idle()
