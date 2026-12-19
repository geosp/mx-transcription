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


async def run_url_source_fields(sessions: Any) -> None:
    """A URL job starts with null source columns and learns them via `set_source`."""
    jobs = JobRepository(sessions)
    job = await jobs.create(
        job_values(
            source_filename=None,
            source_content_type=None,
            source_size=None,
            source_sha256=None,
            source_key=None,
            source_url="https://example.com/a.mp3",
        )
    )
    assert job.source_url == "https://example.com/a.mp3"
    assert (job.source_filename, job.source_size, job.source_sha256, job.source_key) == (
        None, None, None, None
    )  # fmt: skip
    assert await jobs.set_source(
        job.id,
        attempt=1,
        filename="a.mp3",
        content_type="audio/mpeg",
        size=12,
        sha256="s" * 64,
        key=f"jobs/{job.id}/source/1",
    )
    landed = await jobs.get(job.id)
    assert landed is not None and landed.source_filename == "a.mp3"
    assert landed.source_size == 12 and landed.source_content_type == "audio/mpeg"
    assert landed.source_key is not None and landed.source_key.endswith("source/1")
    assert landed.source_attempt == 1

    # The attempt fence: a higher attempt may supersede a committed source; a lower
    # (zombie) one may never overwrite it (issue #3, M6).
    assert await jobs.set_source(
        job.id, attempt=2, filename="c.mp3", content_type="audio/mpeg",
        size=99, sha256="c" * 64, key=f"jobs/{job.id}/source/2",
    )  # fmt: skip
    assert not await jobs.set_source(
        job.id, attempt=1, filename="d.mp3", content_type=None,
        size=1, sha256="d" * 64, key=f"jobs/{job.id}/source/1",
    )  # fmt: skip
    superseded = await jobs.get(job.id)
    assert superseded is not None and superseded.source_key.endswith("source/2")
    assert superseded.source_attempt == 2 and superseded.source_filename == "c.mp3"

    assert await jobs.mark(job.id, "complete", stage="done", progress=1.0)
    assert not await jobs.set_source(job.id, attempt=3, filename="b.mp3", content_type=None,
                                     size=1, sha256="x", key="k")  # fmt: skip
    await jobs.delete(job.id)


async def run_running_mark_rejects_cancelled_and_missing_jobs(sessions: Any) -> None:
    jobs = JobRepository(sessions)
    job = await jobs.create(job_values())
    assert await jobs.request_cancel(job.id)
    assert not await jobs.mark(job.id, "running", stage="preparing", progress=0.0)
    unchanged = await jobs.get(job.id)
    assert unchanged is not None and unchanged.status == "queued"
    assert unchanged.cancel_requested is True
    assert await jobs.mark(job.id, "cancelled", stage="done")
    assert not await jobs.mark(job.id, "running", stage="transcribing", progress=0.1)
    gone = await jobs.create(job_values())
    assert await jobs.delete(gone.id)
    assert not await jobs.mark(gone.id, "running", stage="preparing", progress=0.0)
    running = await jobs.create(job_values())
    assert await jobs.mark(running.id, "running", stage="preparing", progress=0.0)
    assert await jobs.request_cancel(running.id)
    assert await jobs.mark(running.id, "running", stage="transcribing", progress=0.1)
    assert await jobs.mark(running.id, "cancelled", stage="done")


async def test_running_mark_rejects_cancelled_and_missing_jobs(sessions: Any) -> None:
    await run_running_mark_rejects_cancelled_and_missing_jobs(sessions)

async def test_job_lifecycle(sessions: Any) -> None:
    await run_job_lifecycle(sessions)


async def test_url_source_fields(sessions: Any) -> None:
    await run_url_source_fields(sessions)


async def test_set_progress_respects_the_attempt_fence(sessions: Any) -> None:
    """A `fetch_media` progress write fenced to its attempt is dropped once a higher attempt
    has committed the source, so a lingering zombie cannot regress stage/progress (D5)."""
    jobs = JobRepository(sessions)
    job = await jobs.create(
        job_values(
            source_filename=None, source_content_type=None, source_size=None,
            source_sha256=None, source_key=None, source_url="https://example.com/a.mp3",
        )
    )  # fmt: skip
    assert await jobs.set_progress(job.id, stage="downloading", progress=0.02, attempt=1)
    assert (await jobs.get(job.id)).stage == "downloading"

    # A higher attempt commits the source, setting source_attempt=2.
    assert await jobs.set_source(
        job.id,
        attempt=2,
        filename="c.mp3",
        content_type="audio/mpeg",
        size=9,
        sha256="c" * 64,
        key=f"jobs/{job.id}/source/2",
    )

    # The lower (zombie) attempt's progress write is refused and leaves the row untouched.
    assert not await jobs.set_progress(job.id, stage="downloading", progress=0.0, attempt=1)
    after = await jobs.get(job.id)
    assert after is not None and after.stage == "downloading" and after.progress == 0.02

    # The committing attempt (equal) and a future higher attempt may still write; an unfenced
    # write is never gated by the attempt fence.
    assert await jobs.set_progress(job.id, stage="downloading", progress=0.04, attempt=2)
    assert await jobs.set_progress(job.id, stage="downloading", progress=0.05, attempt=3)
    assert await jobs.set_progress(job.id, stage="preparing", progress=0.1)
    assert (await jobs.get(job.id)).stage == "preparing"
    await jobs.delete(job.id)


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
