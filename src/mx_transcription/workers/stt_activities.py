"""STT queue activity: send normalized audio to the selected engine and store its result.

`transcribe_audio`:

1. Reuses `jobs/<id>/work/engine-result.json` when it exists for the same audio and
   request (its fingerprint matches), so a retry never repeats finished inference.
2. Otherwise asks the engine for its live capabilities, then posts the audio through the
   job's engine only. An accepted job never moves to another engine.
3. Writes engine progress events to the job row (throttled) and heartbeats throughout.
4. Stores the result envelope and records it as an artifact.

Provider errors become typed `ApplicationError`s: outages retry with the workflow's
backoff; a timeout retries once; a refused request or a malformed answer fails the job.

Replaces the inference half of MxWhisper `activities/transcribe.py` and
`services/whisper_service.py` (00d5f45): the model now runs in an engine service.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from temporalio import activity
from temporalio.exceptions import ApplicationError

from mx_transcription.domain.jobs import stage_progress
from mx_transcription.persistence.repositories import ArtifactRepository, JobRepository
from mx_transcription.storage.base import ArtifactStore
from mx_transcription.storage.keys import engine_result_key
from mx_transcription.transcription.capabilities import installed_engine
from mx_transcription.transcription.providers.base import (
    EngineError,
    EngineInvalidResponse,
    EngineRequestError,
    EngineTimeout,
    EngineUnavailable,
    ProviderRequest,
    TranscriptionProvider,
)
from mx_transcription.transcription.results import EngineResult, request_fingerprint
from mx_transcription.workers.heartbeat import HEARTBEAT_INTERVAL_SEC, HeartbeatPacemaker
from mx_transcription.workers.types import (
    TRANSCRIBE_AUDIO_ACTIVITY,
    TranscribeAudioInput,
    TranscribeAudioResult,
)

logger = logging.getLogger(__name__)

PROGRESS_MIN_INTERVAL_SEC = 2.0


def engine_failure(exc: EngineError, attempt: int) -> ApplicationError:
    if isinstance(exc, EngineUnavailable):
        return ApplicationError(str(exc), type="engine_unavailable")
    if isinstance(exc, EngineTimeout):
        return ApplicationError(str(exc), type="engine_timeout", non_retryable=attempt >= 2)
    if isinstance(exc, EngineRequestError):
        return ApplicationError(str(exc), type="engine_rejected", non_retryable=True)
    if isinstance(exc, EngineInvalidResponse):
        return ApplicationError(str(exc), type="engine_invalid_response", non_retryable=True)
    return ApplicationError(str(exc), type="internal_error", non_retryable=True)


class SttActivities:
    def __init__(
        self,
        *,
        jobs: JobRepository,
        artifacts: ArtifactRepository,
        store: ArtifactStore,
        provider_factory: Callable[[str], TranscriptionProvider],
        heartbeat_interval_sec: float = HEARTBEAT_INTERVAL_SEC,
        progress_min_interval_sec: float = PROGRESS_MIN_INTERVAL_SEC,
    ) -> None:
        self.jobs = jobs
        self.artifacts = artifacts
        self.store = store
        self.provider_factory = provider_factory
        self.heartbeat_interval_sec = heartbeat_interval_sec
        self.progress_min_interval_sec = progress_min_interval_sec

    async def _existing(self, key: str, fingerprint: str) -> EngineResult | None:
        if await self.store.size(key) is None:
            return None
        try:
            result = EngineResult.model_validate_json(await self.store.read_bytes(key))
        except ValueError:
            logger.warning("ignoring unreadable stored engine result %s", key)
            return None
        return result if result.fingerprint == fingerprint else None

    @activity.defn(name=TRANSCRIBE_AUDIO_ACTIVITY)
    async def transcribe_audio(self, req: TranscribeAudioInput) -> TranscribeAudioResult:
        job = await self.jobs.get(req.job_id)
        if job is None or job.is_terminal:
            raise ApplicationError(
                f"job {req.job_id} is no longer active", type="internal_error", non_retryable=True
            )
        key = engine_result_key(req.job_id)
        fingerprint = request_fingerprint(
            audio_sha256=req.audio_sha256,
            engine=req.engine,
            language=req.language,
            word_timestamps=req.word_timestamps,
            options=req.options,
        )
        existing = await self._existing(key, fingerprint)
        if existing is not None:
            logger.info("job %s: reusing stored engine result", req.job_id)
            return TranscribeAudioResult(
                result_key=key,
                segment_count=len(existing.raw.segments),
                language=existing.raw.language,
                reused=True,
            )

        provider = self.provider_factory(req.engine)
        pacemaker = HeartbeatPacemaker(self.heartbeat_interval_sec)
        last_write = 0.0

        async def on_progress(processed: float, total: float | None) -> None:
            nonlocal last_write
            total = total or req.audio_duration_seconds
            fraction = processed / total if total else 0.0
            pacemaker.update({"processed_seconds": processed, "total_seconds": total})
            now = time.monotonic()
            if now - last_write < self.progress_min_interval_sec:
                return
            last_write = now
            await self.jobs.set_progress(
                req.job_id,
                stage="transcribing",
                progress=stage_progress("transcribing", fraction),
                detail={"processed_seconds": round(processed, 2), "total_seconds": total},
            )

        attempt = activity.info().attempt
        try:
            async with pacemaker:
                description = await provider.describe()
                async with self.store.local_path(req.audio_key) as audio:
                    raw = await provider.transcribe(
                        audio,
                        ProviderRequest(
                            language=req.language,
                            word_timestamps=req.word_timestamps,
                            options=dict(req.options),
                        ),
                        on_progress=on_progress,
                    )
        except EngineError as exc:
            logger.warning("job %s: engine call failed (attempt %d): %s", req.job_id, attempt, exc)
            raise engine_failure(exc, attempt) from exc

        envelope = EngineResult(
            fingerprint=fingerprint,
            engine=req.engine,
            provider=installed_engine(req.engine).provider,
            model=raw.model or description.model,
            model_version=raw.model_version or description.model_version,
            capabilities=description.capabilities,
            raw=raw,
        )
        stored = await self.store.put_bytes(key, envelope.model_dump_json().encode())
        await self.artifacts.put(
            req.job_id,
            kind="engine_result",
            format="json",
            storage_key=key,
            content_type="application/json",
            size_bytes=stored.size,
            sha256=stored.sha256,
        )
        await self.jobs.set_progress(
            req.job_id, stage="transcribing", progress=stage_progress("transcribing", 1.0)
        )
        return TranscribeAudioResult(
            result_key=key, segment_count=len(raw.segments), language=raw.language, reused=False
        )
