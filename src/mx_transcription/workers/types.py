"""Names and payloads shared by the API and both Temporal workers.

Standard library only: the API imports this to start workflows by name, and the
workflow sandbox imports it, without pulling in SQLAlchemy, HTTP clients or media code.
Payloads carry ids, storage keys and small metadata only, never audio or transcript
text, so workflow histories stay small (MxWhisper's chunk lists in activity results
bloated them).

Pattern adapted from mx-tts-engine `workers/types.py` (9374bcb).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

CPU_TASK_QUEUE = "transcription-cpu"
STT_TASK_QUEUE = "transcription-stt"

TRANSCRIPTION_WORKFLOW = "TranscriptionWorkflow"
MARK_JOB_ACTIVITY = "mark_job"
FETCH_MEDIA_ACTIVITY = "fetch_media"
PREPARE_MEDIA_ACTIVITY = "prepare_media"
TRANSCRIBE_AUDIO_ACTIVITY = "transcribe_audio"
FINALIZE_TRANSCRIPT_ACTIVITY = "finalize_transcript"


def transcription_workflow_id(job_id: str) -> str:
    """Deterministic per job, like MxWhisper's `transcribe-{job_id}`."""
    return f"transcription-{job_id}"


@dataclass
class TranscriptionInput:
    """Snapshot taken at submission; the workflow never re-reads request settings."""

    job_id: str
    engine: str
    language: str | None = None
    word_timestamps: bool = False
    options: dict[str, Any] = field(default_factory=dict)
    formats: list[str] = field(default_factory=lambda: ["json", "txt", "srt", "vtt"])
    # Set only for URL jobs; old upload histories never carry it, so they replay unchanged.
    source_url: str | None = None
    # Wall clock the fetch activity must stay inside; from FETCH_TIMEOUT_SEC at submit.
    fetch_wall_timeout_sec: float = 1800.0


@dataclass
class FetchMediaInput:
    job_id: str
    url: str


@dataclass
class MarkJobInput:
    job_id: str
    status: str
    stage: str | None = None
    progress: float | None = None
    error_code: str | None = None
    error_message: str | None = None


@dataclass
class PrepareMediaInput:
    job_id: str


@dataclass
class PreparedMedia:
    audio_key: str
    audio_sha256: str
    audio_duration_seconds: float
    source_duration_seconds: float | None


@dataclass
class TranscribeAudioInput:
    job_id: str
    engine: str
    audio_key: str
    audio_sha256: str
    audio_duration_seconds: float
    language: str | None = None
    word_timestamps: bool = False
    options: dict[str, Any] = field(default_factory=dict)


@dataclass
class TranscribeAudioResult:
    result_key: str
    segment_count: int
    language: str | None
    reused: bool


@dataclass
class FinalizeTranscriptInput:
    job_id: str
    result_key: str
    formats: list[str] = field(default_factory=lambda: ["json", "txt", "srt", "vtt"])


@dataclass
class FinalizeTranscriptResult:
    segment_count: int
    language: str | None
    artifact_formats: list[str]
