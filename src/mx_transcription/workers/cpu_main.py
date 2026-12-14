"""CPU worker: hosts `TranscriptionWorkflow` and the media, status and artifact activities.

Run with `python -m mx_transcription.workers.cpu_main`. Needs FFmpeg/FFprobe and the
shared storage root; imports no ML library.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextlib import suppress
from datetime import timedelta
from typing import Any

from temporalio.client import Client
from temporalio.worker import Worker

from mx_transcription.config import Settings, get_settings
from mx_transcription.logging_config import setup_logging
from mx_transcription.persistence.db import create_engine, session_factory
from mx_transcription.persistence.repositories import (
    ArtifactRepository,
    JobRepository,
    SegmentRepository,
)
from mx_transcription.storage.filesystem import FilesystemArtifactStore
from mx_transcription.workers.cpu_activities import CpuActivities
from mx_transcription.workers.fetch_client import FetchClient
from mx_transcription.workers.types import CPU_TASK_QUEUE
from mx_transcription.workers.workflows import TranscriptionWorkflow

logger = logging.getLogger(__name__)

HEARTBEAT_THROTTLE = timedelta(seconds=5)

MAX_CONCURRENT_CPU_ACTIVITIES = 4


def cpu_activity_list(activities: CpuActivities) -> list[Callable[..., Any]]:
    return [
        activities.mark_job,
        activities.fetch_media,
        activities.prepare_media,
        activities.finalize_transcript,
    ]


def build_cpu_worker(
    client: Client,
    activities: CpuActivities,
    *,
    max_concurrent: int = MAX_CONCURRENT_CPU_ACTIVITIES,
    **options: Any,
) -> Worker:
    return Worker(
        client,
        task_queue=CPU_TASK_QUEUE,
        workflows=[TranscriptionWorkflow],
        activities=cpu_activity_list(activities),
        max_concurrent_activities=max_concurrent,
        # Cancellation reaches an activity only on a heartbeat reply; the SDK otherwise
        # throttles heartbeats to 0.8 x heartbeat_timeout (48 s), delaying cancels.
        max_heartbeat_throttle_interval=HEARTBEAT_THROTTLE,
        default_heartbeat_throttle_interval=HEARTBEAT_THROTTLE,
        **options,
    )


def build_cpu_activities(settings: Settings, sessions: Any) -> CpuActivities:
    store = FilesystemArtifactStore(settings.storage_root)
    store.prepare()
    fetcher = (
        FetchClient(
            settings.fetcher_url,
            settings.fetch_api_key or None,
            timeout_sec=settings.fetch_timeout_sec,
        )
        if settings.fetcher_url
        else None
    )
    return CpuActivities(
        jobs=JobRepository(sessions),
        segments=SegmentRepository(sessions),
        artifacts=ArtifactRepository(sessions),
        store=store,
        max_media_duration_sec=settings.max_media_duration_sec,
        ffprobe_timeout_sec=settings.ffprobe_timeout_sec,
        ffmpeg_timeout_sec=settings.ffmpeg_timeout_sec,
        fetcher=fetcher,
        max_upload_bytes=settings.max_upload_bytes,
    )


async def _recover_sources(activities: CpuActivities) -> None:
    while True:
        try:
            await activities.reclaim_terminal_sources()
        except Exception:
            logger.exception("could not reclaim abandoned URL source objects")
        await asyncio.sleep(3600)


async def run() -> None:
    settings = get_settings()
    engine = create_engine(settings.database_url)
    client = await Client.connect(settings.temporal_address, namespace=settings.temporal_namespace)
    activities = build_cpu_activities(settings, session_factory(engine))
    worker = build_cpu_worker(client, activities)
    recovery = asyncio.create_task(_recover_sources(activities))
    logger.info("polling task queue %r at %s", CPU_TASK_QUEUE, settings.temporal_address)
    try:
        await worker.run()
    finally:
        recovery.cancel()
        with suppress(asyncio.CancelledError):
            await recovery
        if activities.fetcher is not None:
            await activities.fetcher.close()
        await engine.dispose()


def main() -> None:
    settings = get_settings()
    setup_logging(settings.log_level, settings.log_format)
    asyncio.run(run())


if __name__ == "__main__":
    main()
