"""Transcription job lifecycle: statuses, stages, progress weights and failure codes.

Import-light (standard library only) so the API, both workers and the workflow sandbox
can share it.

    queued -> running -> complete
                     \\-> failed
                     \\-> cancelled

`running` moves through the stages `downloading` (URL jobs only: fetch the media),
`preparing` (probe and normalize), `transcribing` (the engine call) and `finalizing`
(canonical transcript and artifacts). Progress is one number from 0 to 1: each stage
owns a slice, and the transcribing slice advances with the engine's progress events
when it sends them. A job is in one stage at a time, so the `downloading` and
`preparing` slices may share their start without ambiguity.
"""

from __future__ import annotations

from typing import Literal

JobStatus = Literal["queued", "running", "complete", "failed", "cancelled"]
ACTIVE_STATUSES: tuple[JobStatus, ...] = ("queued", "running")
TERMINAL_STATUSES: tuple[JobStatus, ...] = ("complete", "failed", "cancelled")

JobStage = Literal["queued", "downloading", "preparing", "transcribing", "finalizing", "done"]

STAGE_PROGRESS: dict[str, tuple[float, float]] = {
    "queued": (0.0, 0.0),
    "downloading": (0.0, 0.05),
    "preparing": (0.0, 0.1),
    "transcribing": (0.1, 0.9),
    "finalizing": (0.9, 1.0),
    "done": (1.0, 1.0),
}

# Why a job failed. Stable values that clients may branch on.
JobErrorCode = Literal[
    "media_invalid",
    "media_too_long",
    "media_unavailable",
    "media_too_large",
    "engine_unavailable",
    "engine_rejected",
    "engine_timeout",
    "engine_invalid_response",
    "transcript_invalid",
    "workflow_lost",
    "internal_error",
]
JOB_ERROR_CODES: tuple[str, ...] = JobErrorCode.__args__  # type: ignore[attr-defined]


def stage_progress(stage: str, fraction: float = 0.0) -> float:
    """Overall progress for `fraction` (0-1) of the way through `stage`."""
    start, end = STAGE_PROGRESS[stage]
    fraction = min(max(fraction, 0.0), 1.0)
    return round(start + (end - start) * fraction, 4)
