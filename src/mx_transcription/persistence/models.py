"""SQLAlchemy models for application state in PostgreSQL.

Adapted from MxWhisper `app/data/models.py` (00d5f45). MxWhisper's `Job`, `AudioFile`
and `Transcription` (job orchestration, checksummed source and result, split across
three tables) become one `TranscriptionJob` row plus `Artifact` rows; segments move
from a JSONB blob into `TranscriptSegment` rows so a client can page through a long
transcript or ask for a time range without loading all of it. Users, roles, chunks,
topics, collections and pgvector columns are gone (see docs/source-extraction.md).

Types stay portable (JSON with a JSONB variant, timezone-aware datetimes) so the
ordinary test suite can run the same models on SQLite.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

JSONType = JSON().with_variant(JSONB(), "postgresql")


class UTCDateTime(TypeDecorator[datetime]):
    """Timezone-aware UTC datetimes on every backend (SQLite drops the zone)."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("naive datetime")
        return value

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class TranscriptionJob(Base):
    __tablename__ = "transcription_jobs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    status: Mapped[str] = mapped_column(String(16))
    stage: Mapped[str] = mapped_column(String(16), default="queued")
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    progress_detail: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    # Incremented on every change; SSE uses it as the event id.
    revision: Mapped[int] = mapped_column(Integer, default=0)
    workflow_id: Mapped[str] = mapped_column(String(80), unique=True)

    engine: Mapped[str] = mapped_column(String(64))
    language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    word_timestamps: Mapped[bool] = mapped_column(Boolean, default=False)
    options: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    formats: Mapped[list[str]] = mapped_column(JSONType, default=list)

    idempotency_key: Mapped[str | None] = mapped_column(String(128), unique=True, nullable=True)
    request_fingerprint: Mapped[str] = mapped_column(String(64))
    submitted_by: Mapped[str | None] = mapped_column(String(16), nullable=True)

    # For upload jobs these are filled at submit; URL jobs learn them when the
    # download lands, so they stay null until `fetch_media` records the source.
    source_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    source_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_content_type: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_size: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    source_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # Which `fetch_media` attempt committed the source; a fence so a timed-out zombie
    # attempt can't overwrite a committed source's bytes or provenance (issue #3, M6).
    source_attempt: Mapped[int | None] = mapped_column(Integer, nullable=True)

    media: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)

    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    __table_args__ = (
        Index("ix_transcription_jobs_created_at", "created_at"),
        Index("ix_transcription_jobs_status", "status"),
    )


class TranscriptSegment(Base):
    __tablename__ = "transcript_segments"

    job_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("transcription_jobs.id", ondelete="CASCADE"), primary_key=True
    )
    idx: Mapped[int] = mapped_column(Integer, primary_key=True)
    segment_id: Mapped[str] = mapped_column(String(32))
    start_seconds: Mapped[float] = mapped_column(Float)
    end_seconds: Mapped[float] = mapped_column(Float)
    text: Mapped[str] = mapped_column(Text)
    char_start: Mapped[int] = mapped_column(Integer)
    char_end: Mapped[int] = mapped_column(Integer)
    speaker: Mapped[str | None] = mapped_column(String(64), nullable=True)
    words: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONType, nullable=True)

    __table_args__ = (Index("ix_transcript_segments_job_start", "job_id", "start_seconds"),)


class Artifact(Base):
    __tablename__ = "artifacts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("transcription_jobs.id", ondelete="CASCADE")
    )
    # source | audio | engine_result | transcript
    kind: Mapped[str] = mapped_column(String(32))
    format: Mapped[str] = mapped_column(String(16))
    storage_key: Mapped[str] = mapped_column(String(512))
    content_type: Mapped[str] = mapped_column(String(128))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    __table_args__ = (UniqueConstraint("job_id", "kind", "format", name="uq_artifact_job_kind"),)


class EngineConfig(Base):
    """One row (`id='runtime'`): enabled engines and the default (mx-tts-engine D3)."""

    __tablename__ = "engine_config"

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    enabled_engines: Mapped[list[str]] = mapped_column(JSONType)
    default_engine: Mapped[str] = mapped_column(String(64))
    source_env_fingerprint: Mapped[str] = mapped_column(String(64))
    revision: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
