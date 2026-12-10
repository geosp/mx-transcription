"""`TranscriptionWorkflow`: prepare media, transcribe, finalize, with status marks.

    mark running/preparing -> prepare_media      (CPU queue: probe, validate, normalize)
    mark transcribing      -> transcribe_audio   (STT queue: engine call, raw result saved)
    mark finalizing        -> finalize_transcript (CPU queue: canonical transcript, artifacts)
    mark complete

The workflow is deterministic and passes only ids, keys and small metadata. Every
activity heartbeats and has a `heartbeat_timeout`, so a dead worker's attempt fails in
about a minute and is retried elsewhere. Retries are bounded; activities raise
non-retryable `ApplicationError`s typed with a job error code for failures that cannot
improve on retry (invalid media, a refused request). Cancellation waits for the running
activity to stop, then records `cancelled`. Status writes run to completion even if
cancellation arrives mid-write; a cancellation received during a step-mark is then
re-raised, so a job cancelled while queued never runs on. Final status writes swallow
the re-raise, since the job has already reached its outcome.

Adapted from MxWhisper `app/workflows/transcribe/workflow.py` (00d5f45) for the steps
and IDs-only payloads, and from mx-tts-engine `workers/workflows.py` (9374bcb) for the
status marks and cancellation handling. Hosted by the CPU worker; imports no activity
code.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from datetime import timedelta
from typing import TypeVar

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError, CancelledError
from temporalio.exceptions import TimeoutError as ActivityTimeoutError
from temporalio.workflow import ActivityCancellationType

with workflow.unsafe.imports_passed_through():
    from mx_transcription.domain.jobs import JOB_ERROR_CODES
    from mx_transcription.workers.types import (
        CPU_TASK_QUEUE,
        FINALIZE_TRANSCRIPT_ACTIVITY,
        MARK_JOB_ACTIVITY,
        PREPARE_MEDIA_ACTIVITY,
        STT_TASK_QUEUE,
        TRANSCRIBE_AUDIO_ACTIVITY,
        TRANSCRIPTION_WORKFLOW,
        FinalizeTranscriptInput,
        FinalizeTranscriptResult,
        MarkJobInput,
        PreparedMedia,
        PrepareMediaInput,
        TranscribeAudioInput,
        TranscribeAudioResult,
        TranscriptionInput,
    )

T = TypeVar("T")

HEARTBEAT_TIMEOUT = timedelta(seconds=60)

PREPARE_START_TO_CLOSE = timedelta(hours=1)
PREPARE_RETRY = RetryPolicy(maximum_attempts=3, initial_interval=timedelta(seconds=2))

# An engine call can take hours for long audio on CPU; heartbeats catch a dead worker.
TRANSCRIBE_START_TO_CLOSE = timedelta(hours=5)
TRANSCRIBE_SCHEDULE_TO_CLOSE = timedelta(hours=12)
TRANSCRIBE_RETRY = RetryPolicy(
    maximum_attempts=6,
    initial_interval=timedelta(seconds=10),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(minutes=2),
)

FINALIZE_START_TO_CLOSE = timedelta(minutes=15)
FINALIZE_RETRY = RetryPolicy(maximum_attempts=3, initial_interval=timedelta(seconds=2))

MARK_START_TO_CLOSE = timedelta(seconds=30)
MARK_RETRY = RetryPolicy(maximum_attempts=5)


async def _finish_uninterruptible(coro: Awaitable[T], *, rethrow_cancellation: bool = True) -> T:
    """Run `coro` to completion even if workflow cancellation arrives mid-flight.

    Swallowing the cancellation here must not lose it: unless this is a final status
    write (`rethrow_cancellation=False`), the cancellation is re-raised once the
    write completes, so the workflow stops instead of continuing as if never cancelled.
    """
    task = asyncio.ensure_future(coro)
    pending: BaseException | None = None
    while True:
        try:
            result = await asyncio.shield(task)
            break
        except (asyncio.CancelledError, CancelledError) as exc:
            pending = exc
    if pending is not None and rethrow_cancellation:
        raise pending
    return result


def _failure(exc: ActivityError, step: str) -> tuple[str, str]:
    """(job error code, message) for a failed activity."""
    cause = exc.cause
    if isinstance(cause, ApplicationError):
        code = cause.type if cause.type in JOB_ERROR_CODES else "internal_error"
        return code, cause.message
    if isinstance(cause, ActivityTimeoutError):
        code = "engine_timeout" if step == "transcribing" else "internal_error"
        kind = cause.type.name.lower() if cause.type is not None else "timeout"
        return code, f"{step} timed out ({kind})"
    return "internal_error", f"{step} failed: {cause or exc}"


@workflow.defn(name=TRANSCRIPTION_WORKFLOW)
class TranscriptionWorkflow:
    @workflow.run
    async def run(self, input: TranscriptionInput) -> str:
        job_id = input.job_id
        step = "preparing"
        try:
            await self._mark(MarkJobInput(job_id, "running", stage="preparing", progress=0.0))
            prepared = await workflow.execute_activity(
                PREPARE_MEDIA_ACTIVITY,
                PrepareMediaInput(job_id=job_id),
                result_type=PreparedMedia,
                task_queue=CPU_TASK_QUEUE,
                start_to_close_timeout=PREPARE_START_TO_CLOSE,
                heartbeat_timeout=HEARTBEAT_TIMEOUT,
                retry_policy=PREPARE_RETRY,
                cancellation_type=ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
            )

            step = "transcribing"
            await self._mark(MarkJobInput(job_id, "running", stage="transcribing", progress=0.1))
            transcribed = await workflow.execute_activity(
                TRANSCRIBE_AUDIO_ACTIVITY,
                TranscribeAudioInput(
                    job_id=job_id,
                    engine=input.engine,
                    audio_key=prepared.audio_key,
                    audio_sha256=prepared.audio_sha256,
                    audio_duration_seconds=prepared.audio_duration_seconds,
                    language=input.language,
                    word_timestamps=input.word_timestamps,
                    options=dict(input.options),
                ),
                result_type=TranscribeAudioResult,
                task_queue=STT_TASK_QUEUE,
                start_to_close_timeout=TRANSCRIBE_START_TO_CLOSE,
                schedule_to_close_timeout=TRANSCRIBE_SCHEDULE_TO_CLOSE,
                heartbeat_timeout=HEARTBEAT_TIMEOUT,
                retry_policy=TRANSCRIBE_RETRY,
                cancellation_type=ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
            )

            step = "finalizing"
            await self._mark(MarkJobInput(job_id, "running", stage="finalizing", progress=0.9))
            await workflow.execute_activity(
                FINALIZE_TRANSCRIPT_ACTIVITY,
                FinalizeTranscriptInput(
                    job_id=job_id, result_key=transcribed.result_key, formats=list(input.formats)
                ),
                result_type=FinalizeTranscriptResult,
                task_queue=CPU_TASK_QUEUE,
                start_to_close_timeout=FINALIZE_START_TO_CLOSE,
                heartbeat_timeout=HEARTBEAT_TIMEOUT,
                retry_policy=FINALIZE_RETRY,
                cancellation_type=ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
            )
        except (asyncio.CancelledError, CancelledError):
            await self._mark(MarkJobInput(job_id, "cancelled", stage="done"), final=True)
            raise
        except ActivityError as exc:
            if isinstance(exc.cause, CancelledError):
                await self._mark(MarkJobInput(job_id, "cancelled", stage="done"), final=True)
                raise
            code, message = _failure(exc, step)
            await self._mark(
                MarkJobInput(job_id, "failed", stage=step, error_code=code, error_message=message),
                final=True,
            )
            return "failed"

        await self._mark(MarkJobInput(job_id, "complete", stage="done", progress=1.0), final=True)
        return "complete"

    async def _mark(self, mark: MarkJobInput, *, final: bool = False) -> None:
        """Write a job status. `final` marks end the job, so a cancellation arriving
        during the write is not re-raised; the write itself still completes."""
        await _finish_uninterruptible(
            workflow.execute_activity(
                MARK_JOB_ACTIVITY,
                mark,
                result_type=bool,
                task_queue=CPU_TASK_QUEUE,
                start_to_close_timeout=MARK_START_TO_CLOSE,
                retry_policy=MARK_RETRY,
            )
        )
