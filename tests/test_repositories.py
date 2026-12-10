"""Repositories on SQLite (the same suite runs on PostgreSQL in test_postgres.py)."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest

from mx_transcription.persistence.models import utcnow
from mx_transcription.persistence.repositories import (
    ArtifactRepository,
    DuplicateIdempotencyKey,
    EngineConfigRepository,
    JobRepository,
    SegmentRepository,
    reconcile_job,
)
from tests.fakes.workflows import RecordingGateway


def job_values(**overrides: Any) -> dict[str, Any]:
    job_id = uuid.uuid4().hex
    return {
        "id": job_id,
        "workflow_id": f"transcription-{job_id}",
        "engine": "faster-whisper",
        "language": None,
        "word_timestamps": True,
        "options": {"beam_size": 5},
        "formats": ["json", "srt"],
        "idempotency_key": None,
        "request_fingerprint": "f" * 64,
        "submitted_by": "abc",
        "source_filename": "talk.mp3",
        "source_content_type": "audio/mpeg",
        "source_size": 10,
        "source_sha256": "s" * 64,
        "source_key": f"jobs/{job_id}/source/talk.mp3",
        **overrides,
    }


async def run_job_lifecycle(sessions: Any) -> None:
    jobs = JobRepository(sessions)
    job = await jobs.create(job_values())
    assert (job.status, job.stage, job.revision, job.progress) == ("queued", "queued", 0, 0.0)
    assert job.created_at.tzinfo is not None

    assert await jobs.mark(job.id, "running", stage="preparing", progress=0.0)
    assert await jobs.set_progress(job.id, stage="transcribing", progress=0.5,
                                   detail={"processed_seconds": 10})  # fmt: skip
    running = await jobs.get(job.id)
    assert running is not None and running.revision == 2 and running.started_at is not None
    assert running.progress_detail == {"processed_seconds": 10}

    assert await jobs.mark(job.id, "complete", stage="done", progress=1.0)
    done = await jobs.get(job.id)
    assert done is not None and done.completed_at is not None and done.progress_detail is None
    # Terminal statuses are final.
    assert not await jobs.mark(job.id, "failed", error_code="internal_error")
    assert not await jobs.set_progress(job.id, stage="x", progress=0.1)
    final = await jobs.get(job.id)
    assert final is not None and final.status == "complete" and final.error_code is None

    total, page = await jobs.recent(limit=10)
    assert total >= 1 and page[0].id == job.id
    assert (await jobs.recent(status="failed"))[0] == 0


async def run_idempotency(sessions: Any) -> None:
    jobs = JobRepository(sessions)
    key = f"key-{uuid.uuid4().hex}"
    first = await jobs.create(job_values(idempotency_key=key))
    with pytest.raises(DuplicateIdempotencyKey):
        await jobs.create(job_values(idempotency_key=key))
    found = await jobs.get_by_idempotency_key(key)
    assert found is not None and found.id == first.id


async def run_segments_and_artifacts(sessions: Any) -> None:
    jobs = JobRepository(sessions)
    job = await jobs.create(job_values())
    segments = SegmentRepository(sessions)
    rows = [
        {
            "idx": i, "segment_id": f"seg-{i + 1:06d}", "start_seconds": i * 10.0,
            "end_seconds": i * 10.0 + 9.5, "text": f"text {i}", "char_start": i * 7,
            "char_end": i * 7 + 6, "speaker": None,
            "words": [{"text": "w", "start_seconds": i * 10.0, "end_seconds": i * 10.0 + 1,
                       "probability": 0.5}],
        }
        for i in range(25)
    ]  # fmt: skip
    await segments.replace(job.id, rows)
    await segments.replace(job.id, rows)  # idempotent
    total, page = await segments.page(job.id, offset=20, limit=10)
    assert total == 25 and [r.idx for r in page] == [20, 21, 22, 23, 24]
    total, ranged = await segments.page(job.id, start_seconds=35.0, end_seconds=61.0)
    assert [r.idx for r in ranged] == [3, 4, 5, 6] and total == 4
    assert ranged[0].words is not None and ranged[0].words[0]["probability"] == 0.5

    artifacts = ArtifactRepository(sessions)
    for size in (5, 7):  # replaced, not duplicated
        await artifacts.put(job.id, kind="transcript", format="srt", storage_key="k",
                            content_type="text/plain", size_bytes=size, sha256="h")  # fmt: skip
    listed = await artifacts.for_job(job.id)
    assert len(listed) == 1 and listed[0].size_bytes == 7
    assert await artifacts.get(job.id, kind="transcript", format="vtt") is None

    assert await jobs.delete(job.id)
    assert await jobs.get(job.id) is None
    assert (await segments.page(job.id))[0] == 0 and await artifacts.for_job(job.id) == []


async def run_engine_config(sessions: Any) -> None:
    config = EngineConfigRepository(sessions)
    seeded = await config.seed_from_env(["faster-whisper"], "faster-whisper")
    assert seeded.enabled_engines == ["faster-whisper"] and seeded.revision >= 0
    # Same env: kept, including an API edit made since.
    edited = await config.update(lambda cur: (cur.enabled_engines, cur.default_engine))
    assert edited.revision == seeded.revision + 1
    again = await config.seed_from_env(["faster-whisper"], "faster-whisper")
    assert again.revision == edited.revision


async def test_job_lifecycle(sessions: Any) -> None:
    await run_job_lifecycle(sessions)


async def test_idempotency_key_is_unique(sessions: Any) -> None:
    await run_idempotency(sessions)


async def test_segments_and_artifacts(sessions: Any) -> None:
    await run_segments_and_artifacts(sessions)


async def test_engine_config(sessions: Any) -> None:
    await run_engine_config(sessions)


async def test_reconcile_fails_jobs_whose_workflow_is_gone(sessions: Any) -> None:
    jobs = JobRepository(sessions)
    gateway = RecordingGateway()
    alive = await jobs.create(job_values())
    gateway.statuses[alive.workflow_id] = "RUNNING"
    terminated = await jobs.create(job_values())
    gateway.statuses[terminated.workflow_id] = "TERMINATED"
    young = await jobs.create(job_values())
    cancelled = await jobs.create(job_values())
    gateway.statuses[cancelled.workflow_id] = "CANCELED"

    assert (await reconcile_job(jobs, gateway, alive.id)).status == "queued"  # type: ignore[union-attr]
    lost = await reconcile_job(jobs, gateway, terminated.id)
    assert lost is not None and lost.status == "failed" and lost.error_code == "workflow_lost"
    assert (await reconcile_job(jobs, gateway, young.id)).status == "queued"  # type: ignore[union-attr]
    later = utcnow() + timedelta(minutes=5)
    old = await reconcile_job(jobs, gateway, young.id, now=later)
    assert old is not None and old.status == "failed"
    gone = await reconcile_job(jobs, gateway, cancelled.id)
    assert gone is not None and gone.status == "cancelled"
    gateway.unreachable = True
    unknown = await jobs.create(job_values())
    assert (await reconcile_job(jobs, gateway, unknown.id, now=later)).status == "queued"  # type: ignore[union-attr]
