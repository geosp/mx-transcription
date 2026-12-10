"""Transcription worker: runs `transcribe_audio` against engine services over HTTP.

Run with `python -m mx_transcription.workers.stt_main`. Loads no model and needs no GPU
or FFmpeg; engines are reached at `STT_<ENGINE>_URL`. Concurrency is bounded by
`STT_MAX_CONCURRENT` (default 2): engines serialize their own inference, so extra
concurrent calls only queue there.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

from temporalio.client import Client
from temporalio.worker import Worker

from mx_transcription.config import Settings, get_settings
from mx_transcription.logging_config import setup_logging
from mx_transcription.persistence.db import create_engine, session_factory
from mx_transcription.persistence.repositories import ArtifactRepository, JobRepository
from mx_transcription.storage.filesystem import FilesystemArtifactStore
from mx_transcription.transcription.registry import build_provider
from mx_transcription.workers.stt_activities import SttActivities
from mx_transcription.workers.types import STT_TASK_QUEUE

logger = logging.getLogger(__name__)

HEARTBEAT_THROTTLE = timedelta(seconds=5)


def build_stt_worker(client: Client, activities: SttActivities, *, max_concurrent: int) -> Worker:
    return Worker(
        client,
        task_queue=STT_TASK_QUEUE,
        activities=[activities.transcribe_audio],
        max_concurrent_activities=max_concurrent,
        # Cancellation reaches an activity only on a heartbeat reply; the SDK otherwise
        # throttles heartbeats to 0.8 x heartbeat_timeout (48 s), delaying cancels.
        max_heartbeat_throttle_interval=HEARTBEAT_THROTTLE,
        default_heartbeat_throttle_interval=HEARTBEAT_THROTTLE,
    )


def build_stt_activities(settings: Settings, sessions: Any) -> SttActivities:
    store = FilesystemArtifactStore(settings.storage_root)
    store.prepare()
    return SttActivities(
        jobs=JobRepository(sessions),
        artifacts=ArtifactRepository(sessions),
        store=store,
        provider_factory=lambda engine: build_provider(settings, engine),
    )


async def run() -> None:
    settings = get_settings()
    engine = create_engine(settings.database_url)
    client = await Client.connect(settings.temporal_address, namespace=settings.temporal_namespace)
    worker = build_stt_worker(
        client,
        build_stt_activities(settings, session_factory(engine)),
        max_concurrent=settings.stt_max_concurrent,
    )
    logger.info("polling task queue %r at %s", STT_TASK_QUEUE, settings.temporal_address)
    try:
        await worker.run()
    finally:
        await engine.dispose()


def main() -> None:
    settings = get_settings()
    setup_logging(settings.log_level, settings.log_format)
    asyncio.run(run())


if __name__ == "__main__":
    main()
