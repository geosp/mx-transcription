"""Run a submitted job through the real activities without a Temporal server.

`temporalio.testing.ActivityEnvironment` gives each activity a real activity context
(heartbeats, info), so API tests can produce genuine artifacts and the activity tests can
check each step on its own. The workflow itself is tested on a Temporal dev server in
`test_workflow.py`.
"""

from __future__ import annotations

from typing import Any

from temporalio.testing import ActivityEnvironment

from mx_transcription.api.services import Services
from mx_transcription.config import Settings
from mx_transcription.transcription.registry import build_provider
from mx_transcription.workers.cpu_activities import CpuActivities
from mx_transcription.workers.stt_activities import SttActivities
from mx_transcription.workers.types import (
    FinalizeTranscriptInput,
    MarkJobInput,
    PrepareMediaInput,
    TranscribeAudioInput,
)
from tests.fakes.engine import FakeEngine


def activities(
    services: Services, settings: Settings, engine: FakeEngine
) -> tuple[CpuActivities, SttActivities]:
    cpu = CpuActivities(
        jobs=services.jobs,
        segments=services.segments,
        artifacts=services.artifacts,
        store=services.store,
        max_media_duration_sec=settings.max_media_duration_sec,
        heartbeat_interval_sec=0.05,
    )
    stt = SttActivities(
        jobs=services.jobs,
        artifacts=services.artifacts,
        store=services.store,
        provider_factory=lambda name: build_provider(settings, name, transport=engine.transport),
        heartbeat_interval_sec=0.05,
        progress_min_interval_sec=0.0,
    )
    return cpu, stt


async def run_pipeline(
    services: Services, settings: Settings, engine: FakeEngine, job_id: str
) -> dict[str, Any]:
    cpu, stt = activities(services, settings, engine)
    env = ActivityEnvironment()
    job = await services.jobs.get(job_id)
    assert job is not None
    await env.run(cpu.mark_job, MarkJobInput(job_id, "running", stage="preparing", progress=0.0))
    prepared = await env.run(cpu.prepare_media, PrepareMediaInput(job_id))
    transcribed = await env.run(
        stt.transcribe_audio,
        TranscribeAudioInput(
            job_id=job_id,
            engine=job.engine,
            audio_key=prepared.audio_key,
            audio_sha256=prepared.audio_sha256,
            audio_duration_seconds=prepared.audio_duration_seconds,
            language=job.language,
            word_timestamps=job.word_timestamps,
            options=job.options,
        ),
    )
    finalized = await env.run(
        cpu.finalize_transcript,
        FinalizeTranscriptInput(job_id, transcribed.result_key, formats=job.formats),
    )
    await env.run(cpu.mark_job, MarkJobInput(job_id, "complete", stage="done", progress=1.0))
    return {"prepared": prepared, "transcribed": transcribed, "finalized": finalized}
