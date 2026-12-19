"""CPU queue activities: status writes, URL fetch, media preparation, finalization.

Never imports an ML library or calls an engine.

- `mark_job` records status, stage and progress. Terminal statuses are final.
- `fetch_media` (URL jobs only) streams the media through the isolated fetcher service,
  enforcing the byte and duration caps while it writes, and records the job's source
  fields. Typed failures (`media_unavailable`, `media_too_large`, `media_too_long`,
  `media_invalid`) are non-retryable; connection problems retry a bounded number of times.
- `prepare_media` probes the stored source with FFprobe, enforces the duration limit,
  normalizes the first audio stream to 16 kHz mono FLAC and stores it. Invalid media is a
  non-retryable `media_invalid` / `media_too_long` failure.
- `finalize_transcript` builds and validates the canonical transcript from the stored
  engine result, renders every requested format, stores the artifacts, replaces the
  job's segment rows and records the result summary. Each write replaces what a previous
  attempt wrote, so retries converge.

Replaces the persistence half of MxWhisper `activities/transcribe.py` (00d5f45).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from temporalio import activity
from temporalio.exceptions import ApplicationError

from mx_transcription.domain.jobs import stage_progress
from mx_transcription.domain.transcript import (
    AudioInfo,
    EngineInfo,
    RequestInfo,
    SourceInfo,
    Transcript,
    TranscriptValidationError,
    build_transcript,
)
from mx_transcription.formats import ARTIFACT_FORMATS, FORMATS, ArtifactFormat, render
from mx_transcription.media.probe import (
    NORMALIZED_CHANNELS,
    NORMALIZED_FORMAT,
    NORMALIZED_SAMPLE_RATE,
    MediaInvalidError,
    normalize_audio,
    probe_media,
)
from mx_transcription.media.sniff import check_filename, validate_media_header
from mx_transcription.media.subproc import SubprocessTimeoutError
from mx_transcription.persistence.models import utcnow
from mx_transcription.persistence.repositories import (
    ArtifactRepository,
    JobRecord,
    JobRepository,
    SegmentRepository,
)
from mx_transcription.storage.base import ArtifactStore
from mx_transcription.storage.files import (
    BoundedFileWriter,
    UploadRejectedError,
    UploadTooLargeError,
    reserve_temp_path,
)
from mx_transcription.storage.keys import artifact_key, normalized_audio_key, source_object_key
from mx_transcription.transcription.results import EngineResult
from mx_transcription.workers.fetch_client import FetchClient, FetchFailure
from mx_transcription.workers.heartbeat import HEARTBEAT_INTERVAL_SEC, HeartbeatPacemaker
from mx_transcription.workers.types import (
    FETCH_MEDIA_ACTIVITY,
    FINALIZE_TRANSCRIPT_ACTIVITY,
    MARK_JOB_ACTIVITY,
    PREPARE_MEDIA_ACTIVITY,
    FetchMediaInput,
    FinalizeTranscriptInput,
    FinalizeTranscriptResult,
    MarkJobInput,
    PreparedMedia,
    PrepareMediaInput,
)

logger = logging.getLogger(__name__)

# The core's `BoundedFileWriter` (capped at `max_upload_bytes`) is authoritative for the
# size limit: it is what classifies an over-limit download as a non-retryable
# `media_too_large` (R7, D8). The fetcher is asked for a cap slightly above it — by more
# than one fetcher/client chunk (`_CHUNK` = 64 KiB) — so its own post-200 stream abort can
# never fire before the core writer sees the over-cap byte and turns it into the correct,
# non-retryable error. The fetcher keeps a cap a hair higher purely as a self-defense
# backstop the core never reaches.
FETCHER_HEADROOM_BYTES = 2 * 64 * 1024


def _fail(message: str, code: str, *, retryable: bool = False) -> ApplicationError:
    return ApplicationError(message, type=code, non_retryable=not retryable)


async def _finish_io(operation: Coroutine[Any, Any, None]) -> None:
    """Finish an owned write before cleanup, and deliver any pending cancellation."""
    task = asyncio.create_task(operation)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
        except Exception as exc:
            if cancelled:
                raise asyncio.CancelledError from exc
            raise
    if cancelled:
        raise asyncio.CancelledError
    task.result()


class CpuActivities:
    def __init__(
        self,
        *,
        jobs: JobRepository,
        segments: SegmentRepository,
        artifacts: ArtifactRepository,
        store: ArtifactStore,
        max_media_duration_sec: float,
        ffprobe_timeout_sec: float = 60.0,
        ffmpeg_timeout_sec: float = 1800.0,
        heartbeat_interval_sec: float = HEARTBEAT_INTERVAL_SEC,
        fetcher: FetchClient | None = None,
        max_upload_bytes: int = 2 * 1024**3,
    ) -> None:
        self.jobs = jobs
        self.segments = segments
        self.artifacts = artifacts
        self.store = store
        self.max_media_duration_sec = max_media_duration_sec
        self.ffprobe_timeout_sec = ffprobe_timeout_sec
        self.ffmpeg_timeout_sec = ffmpeg_timeout_sec
        self.heartbeat_interval_sec = heartbeat_interval_sec
        self.fetcher = fetcher
        self.max_upload_bytes = max_upload_bytes

    async def _job(self, job_id: str) -> JobRecord:
        job = await self.jobs.get(job_id)
        if job is None:
            raise _fail(f"job {job_id} no longer exists", "internal_error")
        return job

    async def _active_job(self, job_id: str) -> JobRecord:
        job = await self._job(job_id)
        if job.is_terminal:
            raise _fail(f"job {job_id} is no longer active", "internal_error")
        return job

    @activity.defn(name=FETCH_MEDIA_ACTIVITY)
    async def fetch_media(self, req: FetchMediaInput) -> None:
        if self.fetcher is None:
            raise _fail("no fetcher is configured", "internal_error")
        async with HeartbeatPacemaker(self.heartbeat_interval_sec):
            await self._fetch(req)

    async def _fetch(self, req: FetchMediaInput) -> None:
        job = await self._active_job(req.job_id)
        attempt = activity.info().attempt
        loop = asyncio.get_running_loop()
        writer = BoundedFileWriter(
            self.store.staging_dir,
            max_bytes=self.max_upload_bytes,
            validate_header=validate_media_header,
        )
        try:
            async with self.fetcher.stream(  # type: ignore[union-attr]
                req.url,
                # Ask for a hair more than the authoritative core cap (see FETCHER_HEADROOM_BYTES)
                # so the core writer, not the fetcher's post-200 abort, decides "too large".
                max_bytes=self.max_upload_bytes + FETCHER_HEADROOM_BYTES,
                max_duration_seconds=self.max_media_duration_sec,
            ) as (head, chunks):
                if head.duration_seconds and head.duration_seconds > self.max_media_duration_sec:
                    raise _fail(
                        f"media lasts {head.duration_seconds:.0f}s; the limit is "
                        f"{self.max_media_duration_sec:.0f}s",
                        "media_too_long",
                    )
                await self.jobs.set_progress(
                    job.id,
                    stage="downloading",
                    progress=stage_progress("downloading", 0.0),
                    attempt=attempt,
                )
                last_detail = loop.time()
                async for chunk in chunks:
                    try:
                        await _finish_io(asyncio.to_thread(writer.write, chunk))
                    except UploadTooLargeError as exc:
                        raise _fail(str(exc), "media_too_large") from exc
                    except UploadRejectedError as exc:
                        raise _fail(str(exc), "media_invalid") from exc
                    if loop.time() - last_detail >= HEARTBEAT_INTERVAL_SEC:
                        last_detail = loop.time()
                        await self.jobs.set_progress(
                            job.id,
                            stage="downloading",
                            progress=stage_progress(
                                "downloading", writer.size / self.max_upload_bytes
                            ),
                            detail={"downloaded_bytes": writer.size},
                            attempt=attempt,
                        )
                # `check_filename` mirrors the upload path's extension allowlist; the
                # fetcher normalizes `x-filename` so a legitimate container passes.
                try:
                    check_filename(head.filename)
                except UploadRejectedError as exc:
                    raise _fail(str(exc), "media_invalid") from exc
                await _finish_io(asyncio.to_thread(writer.finish))
            tmp = writer.detach()
        except (UploadRejectedError, UploadTooLargeError) as exc:
            code = "media_invalid" if isinstance(exc, UploadRejectedError) else "media_too_large"
            raise _fail(str(exc), code) from exc
        except FetchFailure as exc:
            raise _fail(str(exc), exc.job_code, retryable=exc.retryable) from exc
        except httpx.HTTPError as exc:
            raise _fail(
                f"fetch failed ({type(exc).__name__})", "media_unavailable", retryable=True
            ) from exc
        finally:
            writer.discard()  # no-op once detach() ran; removes the staging file otherwise

        # Commit is one uninterruptible step so a cancellation can never land between the
        # object being written and the job learning its source key (mirrors the workflow's
        # _finish_uninterruptible). The commit is fenced to this attempt, so a timed-out
        # zombie attempt cannot overwrite a higher attempt's committed source (M6).
        try:
            await self._commit_uninterruptible(
                job, tmp, head.filename, head.content_type, attempt, sha256=writer.sha256
            )
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    async def _commit_uninterruptible(
        self,
        job: JobRecord,
        tmp: Path,
        filename: str,
        content_type: str | None,
        attempt: int,
        *,
        sha256: str | None = None,
    ) -> None:
        await _finish_io(
            self._record_source(job, tmp, filename, content_type, attempt, sha256=sha256)
        )

    async def _record_source(
        self,
        job: JobRecord,
        tmp: Path,
        filename: str,
        content_type: str | None,
        attempt: int,
        *,
        sha256: str | None = None,
    ) -> None:
        # The object is keyed by this attempt, so concurrent attempts never share a path;
        # the recorded row is fenced by attempt in `set_source`, so exactly one attempt
        # owns the source and its recorded sha/size/key always describe the object it
        # just wrote. A losing (zombie/late) attempt drops its own object and changes
        # nothing. (M3 + M6: no dangling key, no provenance mismatch, no clobber.)
        key = source_object_key(job.id, attempt)
        stored = await self.store.put_file(key, tmp, sha256=sha256)
        won = await self.jobs.set_source(
            job.id,
            attempt=attempt,
            filename=filename[:255],
            content_type=content_type,
            size=stored.size,
            sha256=stored.sha256,
            key=stored.key,
        )
        if not won:
            # A higher attempt already committed the source, or the job left the active
            # state: leave the committed source untouched and remove our own object.
            await self.store.delete_prefix(key)
            return
        # A winning (highest) attempt supersedes every lower attempt: while it commits, the
        # only source objects that can exist besides its own are lower attempts' — either
        # superseded committed bytes, or an object a lower attempt left when it died between
        # `put_file` and `set_source`. Reclaim them all except this attempt's own object (each
        # attempt writes only `source/<its-attempt>`), so a re-committed fetch never leaves an
        # orphan and stored bytes stay within the cap (D6, R7). The fetch-start `job` snapshot
        # is deliberately NOT read here: under a heartbeat-timeout overlap it is stale (NULL)
        # and would miss an object a committed lower attempt left behind.
        for prior in range(1, attempt):
            await self.store.delete_prefix(source_object_key(job.id, prior))

    async def reclaim_terminal_sources(self, job_id: str | None = None) -> None:
        # Enumerate before reading the row. Only terminal or deleted jobs have immutable
        # provenance, so no in-flight winner can acquire an object we decide to remove.
        objects = await asyncio.to_thread(self.store.source_attempt_objects, job_id)
        for owner, keys in objects.items():
            job = await self.jobs.get(owner)
            if job is not None and not job.is_terminal:
                continue
            for key in keys:
                if job is None or key != job.source_key:
                    await self.store.delete_prefix(key)

    @activity.defn(name=MARK_JOB_ACTIVITY)
    async def mark_job(self, mark: MarkJobInput) -> bool:
        updated = await self.jobs.mark(
            mark.job_id,
            mark.status,  # type: ignore[arg-type]
            stage=mark.stage,
            progress=mark.progress,
            error_code=mark.error_code,
            error_message=mark.error_message,
        )
        if mark.status in {"cancelled", "failed", "complete"}:
            await self.reclaim_terminal_sources(mark.job_id)
        if not updated:
            logger.info(
                "job %s refused status %s (gone, finished, or cancellation requested)",
                mark.job_id,
                mark.status,
            )
        return updated

    @activity.defn(name=PREPARE_MEDIA_ACTIVITY)
    async def prepare_media(self, req: PrepareMediaInput) -> PreparedMedia:
        job = await self._active_job(req.job_id)
        async with HeartbeatPacemaker(self.heartbeat_interval_sec):
            try:
                return await self._prepare(job)
            except MediaInvalidError as exc:
                raise _fail(str(exc), "media_invalid") from exc
            except SubprocessTimeoutError as exc:
                raise _fail(str(exc), "internal_error", retryable=True) from exc

    async def _prepare(self, job: JobRecord) -> PreparedMedia:
        if not job.source_key:
            # Only reachable if fetch_media did not record the source; treat as internal.
            raise _fail("the source was never stored", "internal_error")
        async with self.store.local_path(job.source_key) as source:
            info = await probe_media(source, timeout_sec=self.ffprobe_timeout_sec)
            if info.duration_seconds and info.duration_seconds > self.max_media_duration_sec:
                raise _fail(
                    f"media lasts {info.duration_seconds:.0f}s; the limit is "
                    f"{self.max_media_duration_sec:.0f}s",
                    "media_too_long",
                )
            tmp = reserve_temp_path(self.store.staging_dir, prefix=".normalize-", suffix=".flac")
            try:
                await normalize_audio(source, tmp, timeout_sec=self.ffmpeg_timeout_sec)
                audio = await probe_media(tmp, timeout_sec=self.ffprobe_timeout_sec)
                if not audio.duration_seconds:
                    raise MediaInvalidError("media contains no decodable audio")
                if audio.duration_seconds > self.max_media_duration_sec:
                    raise _fail(
                        f"audio lasts {audio.duration_seconds:.0f}s; the limit is "
                        f"{self.max_media_duration_sec:.0f}s",
                        "media_too_long",
                    )
                key = normalized_audio_key(job.id)
                stored = await self.store.put_file(key, tmp)
            finally:
                tmp.unlink(missing_ok=True)
        media: dict[str, Any] = {
            "source": info.to_dict(),
            "audio": {
                "format": NORMALIZED_FORMAT,
                "sample_rate": NORMALIZED_SAMPLE_RATE,
                "channels": NORMALIZED_CHANNELS,
                "duration_seconds": audio.duration_seconds,
                "sha256": stored.sha256,
                "size_bytes": stored.size,
            },
        }
        await self.jobs.set_media(job.id, media)
        await self.artifacts.put(
            job.id,
            kind="audio",
            format=NORMALIZED_FORMAT,
            storage_key=stored.key,
            content_type="audio/flac",
            size_bytes=stored.size,
            sha256=stored.sha256,
        )
        await self.jobs.set_progress(
            job.id, stage="preparing", progress=stage_progress("preparing", 1.0)
        )
        return PreparedMedia(
            audio_key=stored.key,
            audio_sha256=stored.sha256,
            audio_duration_seconds=audio.duration_seconds,
            source_duration_seconds=info.duration_seconds,
        )

    @activity.defn(name=FINALIZE_TRANSCRIPT_ACTIVITY)
    async def finalize_transcript(self, req: FinalizeTranscriptInput) -> FinalizeTranscriptResult:
        job = await self._active_job(req.job_id)
        async with HeartbeatPacemaker(self.heartbeat_interval_sec):
            try:
                result = EngineResult.model_validate_json(
                    await self.store.read_bytes(req.result_key)
                )
            except FileNotFoundError as exc:
                raise _fail("the engine result is missing", "internal_error") from exc
            try:
                transcript = self._build(job, result, completed_at=utcnow())
            except TranscriptValidationError as exc:
                raise _fail(f"engine result is invalid: {exc}", "transcript_invalid") from exc
            formats = self._formats(req.formats)
            for fmt in formats:
                spec = FORMATS[fmt]
                stored = await self.store.put_bytes(
                    artifact_key(job.id, spec.extension), render(fmt, transcript)
                )
                await self.artifacts.put(
                    job.id,
                    kind="transcript",
                    format=fmt,
                    storage_key=stored.key,
                    content_type=spec.content_type,
                    size_bytes=stored.size,
                    sha256=stored.sha256,
                )
            await self.segments.replace(job.id, _segment_rows(transcript))
            await self.jobs.set_result(job.id, _summary(transcript))
        return FinalizeTranscriptResult(
            segment_count=transcript.stats.segment_count,
            language=transcript.language,
            artifact_formats=list(formats),
        )

    @staticmethod
    def _formats(requested: list[str]) -> list[ArtifactFormat]:
        wanted = {"json", *requested}
        return [fmt for fmt in ARTIFACT_FORMATS if fmt in wanted]

    @staticmethod
    def _build(job: JobRecord, result: EngineResult, *, completed_at: datetime) -> Transcript:
        media = job.media or {}
        source_media = media.get("source") or {}
        audio_media = media.get("audio") or {}
        return build_transcript(
            result.raw,
            transcription_id=job.id,
            source=SourceInfo(
                # finalize runs only after the source exists (uploaded or fetched), so
                # these are set for every job that reaches here; the fallbacks satisfy
                # the types, never the data.
                filename=job.source_filename or "media",
                content_type=job.source_content_type,
                size_bytes=job.source_size or 0,
                sha256=job.source_sha256 or "",
                duration_seconds=source_media.get("duration_seconds"),
                format_name=source_media.get("format_name"),
                has_video=bool(source_media.get("has_video")),
                audio_codec=source_media.get("audio_codec"),
            ),
            audio=AudioInfo(
                format=audio_media.get("format", NORMALIZED_FORMAT),
                sample_rate=audio_media.get("sample_rate", NORMALIZED_SAMPLE_RATE),
                channels=audio_media.get("channels", NORMALIZED_CHANNELS),
                sha256=audio_media.get("sha256", ""),
                duration_seconds=audio_media.get("duration_seconds"),
            ),
            engine=EngineInfo(
                name=result.engine,
                provider=result.provider,
                model=result.model,
                model_version=result.model_version,
            ),
            request=RequestInfo(
                language=job.language, word_timestamps=job.word_timestamps, options=job.options
            ),
            word_timestamps_supported=result.capabilities.word_timestamps,
            diarization_supported=result.capabilities.speaker_diarization,
            started_at=job.started_at,
            completed_at=completed_at,
        )


def _segment_rows(transcript: Transcript) -> list[dict[str, Any]]:
    return [
        {
            "idx": seg.index,
            "segment_id": seg.id,
            "start_seconds": seg.start_seconds,
            "end_seconds": seg.end_seconds,
            "text": seg.text,
            "char_start": seg.char_start,
            "char_end": seg.char_end,
            "speaker": seg.speaker,
            "words": [w.model_dump() for w in seg.words] if seg.words is not None else None,
        }
        for seg in transcript.segments
    ]


def _summary(transcript: Transcript) -> dict[str, Any]:
    return {
        "schema_version": transcript.schema_version,
        "language": transcript.language,
        "language_source": (
            transcript.language_detection.source if transcript.language_detection else None
        ),
        "language_probability": (
            transcript.language_detection.probability if transcript.language_detection else None
        ),
        "duration_seconds": transcript.audio.duration_seconds,
        "segment_count": transcript.stats.segment_count,
        "word_count": transcript.stats.word_count,
        "character_count": transcript.stats.character_count,
        "engine": transcript.engine.name,
        "model": transcript.engine.model,
        "model_version": transcript.engine.model_version,
        "inference_seconds": transcript.processing.inference_seconds,
        "features": transcript.features.model_dump(),
        "warnings": transcript.processing.warnings[:20],
    }
