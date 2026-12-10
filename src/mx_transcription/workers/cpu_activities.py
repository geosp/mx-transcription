"""CPU queue activities: job status writes, media preparation and transcript finalization.

Never imports an ML library or calls an engine.

- `mark_job` records status, stage and progress. Terminal statuses are final.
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

import logging
from datetime import datetime
from typing import Any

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
from mx_transcription.media.subproc import SubprocessTimeoutError
from mx_transcription.persistence.models import utcnow
from mx_transcription.persistence.repositories import (
    ArtifactRepository,
    JobRecord,
    JobRepository,
    SegmentRepository,
)
from mx_transcription.storage.base import ArtifactStore
from mx_transcription.storage.files import reserve_temp_path
from mx_transcription.storage.keys import artifact_key, normalized_audio_key
from mx_transcription.transcription.results import EngineResult
from mx_transcription.workers.heartbeat import HEARTBEAT_INTERVAL_SEC, HeartbeatPacemaker
from mx_transcription.workers.types import (
    FINALIZE_TRANSCRIPT_ACTIVITY,
    MARK_JOB_ACTIVITY,
    PREPARE_MEDIA_ACTIVITY,
    FinalizeTranscriptInput,
    FinalizeTranscriptResult,
    MarkJobInput,
    PreparedMedia,
    PrepareMediaInput,
)

logger = logging.getLogger(__name__)


def _fail(message: str, code: str, *, retryable: bool = False) -> ApplicationError:
    return ApplicationError(message, type=code, non_retryable=not retryable)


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
    ) -> None:
        self.jobs = jobs
        self.segments = segments
        self.artifacts = artifacts
        self.store = store
        self.max_media_duration_sec = max_media_duration_sec
        self.ffprobe_timeout_sec = ffprobe_timeout_sec
        self.ffmpeg_timeout_sec = ffmpeg_timeout_sec
        self.heartbeat_interval_sec = heartbeat_interval_sec

    async def _job(self, job_id: str) -> JobRecord:
        job = await self.jobs.get(job_id)
        if job is None:
            raise _fail(f"job {job_id} no longer exists", "internal_error")
        return job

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
        if not updated:
            logger.info("job %s is gone or finished; not marking %s", mark.job_id, mark.status)
        return updated

    @activity.defn(name=PREPARE_MEDIA_ACTIVITY)
    async def prepare_media(self, req: PrepareMediaInput) -> PreparedMedia:
        job = await self._job(req.job_id)
        async with HeartbeatPacemaker(self.heartbeat_interval_sec):
            try:
                return await self._prepare(job)
            except MediaInvalidError as exc:
                raise _fail(str(exc), "media_invalid") from exc
            except SubprocessTimeoutError as exc:
                raise _fail(str(exc), "internal_error", retryable=True) from exc

    async def _prepare(self, job: JobRecord) -> PreparedMedia:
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
        job = await self._job(req.job_id)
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
            await self.jobs.set_result(job.id, _summary(transcript, len(result.raw.segments)))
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
                filename=job.source_filename,
                content_type=job.source_content_type,
                size_bytes=job.source_size,
                sha256=job.source_sha256,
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


def _summary(transcript: Transcript, raw_segments: int) -> dict[str, Any]:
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
