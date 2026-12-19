"""Repositories over the async session factory, returning plain records (no ORM objects).

Every job write increments `revision` and refreshes `updated_at`, which the SSE stream
uses to notice changes. Status writes from workers pass `only_if_active=True`, so a
terminal status is final: a late or duplicate write after `complete`, `failed` or
`cancelled` changes nothing. Segment and artifact writes replace what was there, so a
retried activity converges on the same rows instead of failing on a unique constraint
(MxWhisper's chunk insert retry did, per mx-knowledge's research).

`EngineConfigRepository` follows mx-tts-engine's `EngineConfigRepository` (9374bcb):
seeded from an env fingerprint, edited with a compare-and-set on `revision`.
`reconcile_job` follows mx-tts-engine's job reconciliation against Temporal.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, func, insert, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mx_transcription.domain.jobs import ACTIVE_STATUSES, TERMINAL_STATUSES, JobStatus
from mx_transcription.persistence.models import (
    Artifact,
    EngineConfig,
    TranscriptionJob,
    TranscriptSegment,
    utcnow,
)

logger = logging.getLogger(__name__)

Sessions = async_sessionmaker[AsyncSession]
ENGINE_CONFIG_ID = "runtime"
# A job whose workflow Temporal has never heard of counts as lost only after this long.
NOT_FOUND_GRACE_SEC = 60.0
MAX_ERROR_CHARS = 2000


class _Record(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)


class JobRecord(_Record):
    id: str
    status: JobStatus
    stage: str
    progress: float
    progress_detail: dict[str, Any] | None
    revision: int
    workflow_id: str
    engine: str
    language: str | None
    word_timestamps: bool
    options: dict[str, Any]
    formats: list[str]
    idempotency_key: str | None
    request_fingerprint: str
    submitted_by: str | None
    source_url: str | None
    source_filename: str | None
    source_content_type: str | None
    source_size: int | None
    source_sha256: str | None
    source_key: str | None
    source_attempt: int | None
    media: dict[str, Any] | None
    result: dict[str, Any] | None
    error_code: str | None
    error_message: str | None
    cancel_requested: bool
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    completed_at: datetime | None

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES


class SegmentRecord(_Record):
    job_id: str
    idx: int
    segment_id: str
    start_seconds: float
    end_seconds: float
    text: str
    char_start: int
    char_end: int
    speaker: str | None
    words: list[dict[str, Any]] | None


class ArtifactRecord(_Record):
    job_id: str
    kind: str
    format: str
    storage_key: str
    content_type: str
    size_bytes: int
    sha256: str
    created_at: datetime


class EngineConfigRecord(_Record):
    enabled_engines: list[str]
    default_engine: str
    source_env_fingerprint: str
    revision: int
    updated_at: datetime


class DuplicateIdempotencyKey(Exception):  # noqa: N818 - reads as a condition
    """Another job already holds this idempotency key."""


class EngineConfigConflict(RuntimeError):
    """`engine_config` kept changing under an update; the caller may retry."""


def _bump() -> dict[str, Any]:
    return {"revision": TranscriptionJob.revision + 1, "updated_at": utcnow()}


class JobRepository:
    def __init__(self, sessions: Sessions) -> None:
        self.sessions = sessions

    async def create(self, values: dict[str, Any]) -> JobRecord:
        now = utcnow()
        row = TranscriptionJob(
            status="queued",
            stage="queued",
            progress=0.0,
            revision=0,
            cancel_requested=False,
            created_at=now,
            updated_at=now,
            **values,
        )
        async with self.sessions() as session:
            session.add(row)
            try:
                await session.commit()
            except IntegrityError as exc:
                await session.rollback()
                if values.get("idempotency_key"):
                    raise DuplicateIdempotencyKey(values["idempotency_key"]) from exc
                raise
            return JobRecord.model_validate(row)

    async def get(self, job_id: str) -> JobRecord | None:
        async with self.sessions() as session:
            row = await session.get(TranscriptionJob, job_id)
            return JobRecord.model_validate(row) if row else None

    async def get_by_idempotency_key(self, key: str) -> JobRecord | None:
        async with self.sessions() as session:
            row = (
                await session.execute(
                    select(TranscriptionJob).where(TranscriptionJob.idempotency_key == key)
                )
            ).scalar_one_or_none()
            return JobRecord.model_validate(row) if row else None

    async def recent(
        self, *, limit: int = 50, offset: int = 0, status: str | None = None
    ) -> tuple[int, list[JobRecord]]:
        """Jobs newest first, with the total matching count."""
        query = select(TranscriptionJob)
        count = select(func.count()).select_from(TranscriptionJob)
        if status is not None:
            query = query.where(TranscriptionJob.status == status)
            count = count.where(TranscriptionJob.status == status)
        query = query.order_by(TranscriptionJob.created_at.desc(), TranscriptionJob.id.desc())
        async with self.sessions() as session:
            total = (await session.execute(count)).scalar_one()
            rows = (await session.execute(query.offset(offset).limit(limit))).scalars().all()
            return total, [JobRecord.model_validate(r) for r in rows]

    async def list_active(self, job_id: str | None = None) -> list[JobRecord]:
        query = select(TranscriptionJob).where(TranscriptionJob.status.in_(ACTIVE_STATUSES))
        if job_id is not None:
            query = query.where(TranscriptionJob.id == job_id)
        async with self.sessions() as session:
            rows = (await session.execute(query)).scalars().all()
            return [JobRecord.model_validate(r) for r in rows]

    async def _update(
        self,
        job_id: str,
        values: dict[str, Any],
        *,
        only_if_active: bool,
        fence_attempt: int | None = None,
        refuse_cancelled_start: bool = False,
    ) -> bool:
        stmt = update(TranscriptionJob).where(TranscriptionJob.id == job_id)
        if only_if_active:
            stmt = stmt.where(TranscriptionJob.status.in_(ACTIVE_STATUSES))
        if refuse_cancelled_start:
            stmt = stmt.where(
                or_(
                    TranscriptionJob.status != "queued",
                    TranscriptionJob.cancel_requested.is_(False),
                )
            )
        if fence_attempt is not None:
            # A progress write may land only while no higher attempt has already committed
            # the source, so a timed-out zombie cannot drag stage/progress backward.
            stmt = stmt.where(
                or_(
                    TranscriptionJob.source_attempt.is_(None),
                    TranscriptionJob.source_attempt <= fence_attempt,
                )
            )
        async with self.sessions() as session:
            result = await session.execute(stmt.values(**values, **_bump()))
            await session.commit()
            return bool(result.rowcount)  # type: ignore[attr-defined]

    async def mark(
        self,
        job_id: str,
        status: JobStatus,
        *,
        stage: str | None = None,
        progress: float | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> bool:
        """Set the status; False when the job is gone, terminal, or (when starting a queued
        job) cancellation was requested."""
        values: dict[str, Any] = {"status": status}
        now = utcnow()
        if stage is not None:
            values["stage"] = stage
        if progress is not None:
            values["progress"] = progress
        if status == "running":
            values["started_at"] = func.coalesce(TranscriptionJob.started_at, now)
        if status in TERMINAL_STATUSES:
            values["completed_at"] = now
            values["progress_detail"] = None
        if error_code is not None:
            values["error_code"] = error_code
        if error_message is not None:
            values["error_message"] = error_message[:MAX_ERROR_CHARS]
        if status == "cancelled":
            # A cancellation delivered during publication may find a fully committed source.
            # Serialize cancellation with set_source on the same row and drop its artifact.
            stmt = (
                update(TranscriptionJob)
                .where(
                    TranscriptionJob.id == job_id,
                    TranscriptionJob.status.in_(ACTIVE_STATUSES),
                    TranscriptionJob.source_url.is_not(None),
                    TranscriptionJob.stage == "downloading",
                )
                .values(
                    **values,
                    **_bump(),
                    source_filename=None,
                    source_content_type=None,
                    source_size=None,
                    source_sha256=None,
                    source_key=None,
                    source_attempt=None,
                )
            )
            async with self.sessions.begin() as session:
                if (
                    await session.execute(stmt.returning(TranscriptionJob.id))
                ).scalar_one_or_none():
                    await session.execute(
                        delete(Artifact).where(Artifact.job_id == job_id, Artifact.kind == "source")
                    )
                    return True
        return await self._update(
            job_id,
            values,
            only_if_active=True,
            refuse_cancelled_start=status == "running",
        )

    async def set_progress(
        self,
        job_id: str,
        *,
        stage: str,
        progress: float,
        detail: dict[str, Any] | None = None,
        attempt: int | None = None,
    ) -> bool:
        # `attempt` fences a `fetch_media` progress write to its own attempt so a lingering
        # lower (zombie) attempt cannot regress stage/progress after a higher attempt advanced.
        return await self._update(
            job_id,
            {"stage": stage, "progress": progress, "progress_detail": detail},
            only_if_active=True,
            fence_attempt=attempt,
        )

    async def set_media(self, job_id: str, media: dict[str, Any]) -> bool:
        return await self._update(job_id, {"media": media}, only_if_active=True)

    async def set_source(
        self,
        job_id: str,
        *,
        attempt: int,
        filename: str,
        content_type: str | None,
        size: int,
        sha256: str,
        key: str,
    ) -> bool:
        """Record the downloaded source, fenced to the committing attempt (URL jobs).

        True when this attempt won the commit — the job is still active and no higher
        attempt has already claimed the source — and the fields were written; False when
        the job left the active state or a higher attempt already owns it, so a stale
        (zombie) retry can never overwrite a committed source's bytes or provenance.
        """
        stmt = (
            update(TranscriptionJob)
            .where(TranscriptionJob.id == job_id)
            .where(TranscriptionJob.status.in_(ACTIVE_STATUSES))
            .where(
                or_(
                    TranscriptionJob.source_attempt.is_(None),
                    TranscriptionJob.source_attempt <= attempt,
                )
            )
            .values(
                source_filename=filename,
                source_content_type=content_type,
                source_size=size,
                source_sha256=sha256,
                source_key=key,
                source_attempt=attempt,
                **_bump(),
            )
        )
        async with self.sessions.begin() as session:
            if (
                await session.execute(stmt.returning(TranscriptionJob.id))
            ).scalar_one_or_none() is None:
                return False
            await session.execute(
                delete(Artifact).where(Artifact.job_id == job_id, Artifact.kind == "source")
            )
            session.add(
                Artifact(
                    job_id=job_id,
                    kind="source",
                    format=filename.rsplit(".", 1)[-1].lower()[:16],
                    storage_key=key,
                    content_type=content_type or "application/octet-stream",
                    size_bytes=size,
                    sha256=sha256,
                    created_at=utcnow(),
                )
            )
            return True

    async def set_result(self, job_id: str, result: dict[str, Any]) -> bool:
        return await self._update(job_id, {"result": result}, only_if_active=True)

    async def request_cancel(self, job_id: str) -> bool:
        return await self._update(job_id, {"cancel_requested": True}, only_if_active=True)

    async def delete(self, job_id: str) -> bool:
        async with self.sessions() as session:
            await session.execute(
                delete(TranscriptSegment).where(TranscriptSegment.job_id == job_id)
            )
            await session.execute(delete(Artifact).where(Artifact.job_id == job_id))
            result = await session.execute(
                delete(TranscriptionJob).where(TranscriptionJob.id == job_id)
            )
            await session.commit()
            return bool(result.rowcount)  # type: ignore[attr-defined]


class SegmentRepository:
    def __init__(self, sessions: Sessions) -> None:
        self.sessions = sessions

    async def replace(self, job_id: str, rows: Sequence[dict[str, Any]]) -> None:
        """Replace the job's segments in one transaction (idempotent on retry)."""
        async with self.sessions() as session:
            await session.execute(
                delete(TranscriptSegment).where(TranscriptSegment.job_id == job_id)
            )
            if rows:
                await session.execute(
                    insert(TranscriptSegment), [{"job_id": job_id, **row} for row in rows]
                )
            await session.commit()

    async def page(
        self,
        job_id: str,
        *,
        offset: int = 0,
        limit: int = 100,
        start_seconds: float | None = None,
        end_seconds: float | None = None,
    ) -> tuple[int, list[SegmentRecord]]:
        """Segments in time order; a time range keeps segments that overlap it."""
        conditions = [TranscriptSegment.job_id == job_id]
        if start_seconds is not None:
            conditions.append(TranscriptSegment.end_seconds > start_seconds)
        if end_seconds is not None:
            conditions.append(TranscriptSegment.start_seconds < end_seconds)
        async with self.sessions() as session:
            total = (
                await session.execute(
                    select(func.count()).select_from(TranscriptSegment).where(*conditions)
                )
            ).scalar_one()
            rows = (
                (
                    await session.execute(
                        select(TranscriptSegment)
                        .where(*conditions)
                        .order_by(TranscriptSegment.idx)
                        .offset(offset)
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
            return total, [SegmentRecord.model_validate(r) for r in rows]


class ArtifactRepository:
    def __init__(self, sessions: Sessions) -> None:
        self.sessions = sessions

    async def put(
        self,
        job_id: str,
        *,
        kind: str,
        format: str,
        storage_key: str,
        content_type: str,
        size_bytes: int,
        sha256: str,
    ) -> None:
        """Insert or replace the artifact for (job, kind, format)."""
        async with self.sessions() as session:
            await session.execute(
                delete(Artifact).where(
                    Artifact.job_id == job_id, Artifact.kind == kind, Artifact.format == format
                )
            )
            session.add(
                Artifact(
                    job_id=job_id,
                    kind=kind,
                    format=format,
                    storage_key=storage_key,
                    content_type=content_type,
                    size_bytes=size_bytes,
                    sha256=sha256,
                    created_at=utcnow(),
                )
            )
            await session.commit()

    async def for_job(self, job_id: str, *, kind: str | None = None) -> list[ArtifactRecord]:
        query = select(Artifact).where(Artifact.job_id == job_id)
        if kind is not None:
            query = query.where(Artifact.kind == kind)
        async with self.sessions() as session:
            rows = (await session.execute(query.order_by(Artifact.kind, Artifact.format))).scalars()
            return [ArtifactRecord.model_validate(r) for r in rows.all()]

    async def get(self, job_id: str, *, kind: str, format: str) -> ArtifactRecord | None:
        async with self.sessions() as session:
            row = (
                await session.execute(
                    select(Artifact).where(
                        Artifact.job_id == job_id, Artifact.kind == kind, Artifact.format == format
                    )
                )
            ).scalar_one_or_none()
            return ArtifactRecord.model_validate(row) if row else None


def engine_env_fingerprint(enabled: Sequence[str], default: str) -> str:
    canonical = json.dumps(
        {"default": default, "enabled": sorted(set(enabled))}, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


class EngineConfigRepository:
    def __init__(self, sessions: Sessions) -> None:
        self.sessions = sessions

    async def get(self) -> EngineConfigRecord | None:
        async with self.sessions() as session:
            row = await session.get(EngineConfig, ENGINE_CONFIG_ID)
            return EngineConfigRecord.model_validate(row) if row else None

    async def require(self) -> EngineConfigRecord:
        current = await self.get()
        if current is None:
            raise RuntimeError("engine_config has not been seeded; the api lifespan seeds it")
        return current

    async def seed_from_env(self, enabled: Sequence[str], default: str) -> EngineConfigRecord:
        """Reset to the env values when they changed; keep earlier API edits otherwise."""
        fingerprint = engine_env_fingerprint(enabled, default)
        current = await self.get()
        if current is not None and current.source_env_fingerprint == fingerprint:
            return current
        values = {
            "enabled_engines": sorted(set(enabled)),
            "default_engine": default,
            "source_env_fingerprint": fingerprint,
            "updated_at": utcnow(),
        }
        async with self.sessions() as session:
            if current is None:
                session.add(EngineConfig(id=ENGINE_CONFIG_ID, revision=0, **values))
                try:
                    await session.commit()
                except IntegrityError:
                    await session.rollback()
                    current = await self.get()
            if current is not None:
                logger.info("engine env changed; engine_config reset to env values")
                await session.execute(
                    update(EngineConfig)
                    .where(EngineConfig.id == ENGINE_CONFIG_ID)
                    .values(**values, revision=EngineConfig.revision + 1)
                )
                await session.commit()
        return await self.require()

    async def update(
        self,
        change: Callable[[EngineConfigRecord], tuple[list[str], str]],
        *,
        attempts: int = 5,
    ) -> EngineConfigRecord:
        """Apply `change(current) -> (enabled, default)` with a compare-and-set."""
        for _ in range(attempts):
            current = await self.require()
            enabled, default = change(current)
            async with self.sessions() as session:
                result = await session.execute(
                    update(EngineConfig)
                    .where(
                        EngineConfig.id == ENGINE_CONFIG_ID,
                        EngineConfig.revision == current.revision,
                    )
                    .values(
                        enabled_engines=sorted(set(enabled)),
                        default_engine=default,
                        revision=current.revision + 1,
                        updated_at=utcnow(),
                    )
                )
                await session.commit()
            if result.rowcount:  # type: ignore[attr-defined]
                return await self.require()
        raise EngineConfigConflict("engine_config changed concurrently; retry the request")


class WorkflowStatusSource(Protocol):
    async def workflow_status(self, workflow_id: str) -> str | None:
        """Temporal's execution status name (`RUNNING`, ...) or None when unknown."""
        ...


async def reconcile_job(
    jobs: JobRepository,
    temporal: WorkflowStatusSource,
    job_id: str,
    *,
    now: datetime | None = None,
) -> JobRecord | None:
    """Fail an active job whose workflow is no longer running; return the current record."""
    current = now or utcnow()
    for job in await jobs.list_active(job_id):
        try:
            status = await temporal.workflow_status(job.workflow_id)
        except Exception:  # Temporal unreachable: report the stored state unchanged
            logger.warning("could not reach Temporal to reconcile job %s", job.id)
            break
        if status == "RUNNING":
            continue
        if status is None and current - job.created_at < timedelta(seconds=NOT_FOUND_GRACE_SEC):
            continue
        if status == "CANCELED":
            await jobs.mark(job.id, "cancelled", stage="done")
            continue
        reason = f"the job's workflow is {(status or 'not found').lower()}; the job never finished"
        logger.warning("reconciling stale job %s: %s", job.id, reason)
        await jobs.mark(job.id, "failed", error_code="workflow_lost", error_message=reason)
    return await jobs.get(job_id)
