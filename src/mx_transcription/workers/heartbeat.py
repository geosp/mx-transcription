"""Periodic heartbeats for long async activities.

Temporal fails an activity attempt that stops heartbeating for longer than its
`heartbeat_timeout`, and only a heartbeating activity learns that it was cancelled.
`HeartbeatPacemaker` sends a heartbeat every `interval` seconds from a background task
while the activity awaits FFmpeg or an engine call.

Adapted from MxWhisper `app/workflows/transcribe/utils/heartbeat.py` (00d5f45). The
decorator and `ProgressTracker` were dropped; the important change is on the workflow
side, which now sets `heartbeat_timeout`. MxWhisper heartbeated without one, so a hung
activity ran until its one-hour `start_to_close_timeout`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from types import TracebackType
from typing import Any

from temporalio import activity

logger = logging.getLogger(__name__)

HEARTBEAT_INTERVAL_SEC = 10.0


class HeartbeatPacemaker:
    def __init__(self, interval: float = HEARTBEAT_INTERVAL_SEC) -> None:
        self.interval = interval
        self.details: tuple[Any, ...] = ()
        self._task: asyncio.Task[None] | None = None

    def update(self, *details: Any) -> None:
        """Details sent with the next heartbeat (for example progress)."""
        self.details = details

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self.interval)
            try:
                activity.heartbeat(*self.details)
            except Exception as exc:  # never let a heartbeat error kill the activity
                logger.warning("heartbeat failed: %s", exc)

    async def __aenter__(self) -> HeartbeatPacemaker:
        activity.heartbeat(*self.details)
        self._task = asyncio.create_task(self._loop())
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
