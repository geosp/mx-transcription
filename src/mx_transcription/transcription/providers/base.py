"""The transcription provider contract the workers and the API depend on.

A provider turns a local audio file into a `RawTranscription` by calling an inference
service. It never loads a model itself. Errors are classified so the caller can decide
whether to retry:

| Error | Meaning | Worker behaviour |
| --- | --- | --- |
| `EngineUnavailable` | Connection refused, connection dropped, or a 5xx | Retried with backoff |
| `EngineTimeout` | No answer within the request timeout | Retried once |
| `EngineRequestError` | The engine refused the request (4xx) | Fails the job, no retry |
| `EngineInvalidResponse` | The answer does not match the contract | Fails the job, no retry |

Pattern adapted from mx-tts-engine `tts/engines/http.py` (9374bcb).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from mx_transcription.domain.transcript import RawTranscription
from mx_transcription.transcription.capabilities import EngineCapabilities


class EngineError(RuntimeError):
    """Base class for provider failures."""


class EngineUnavailable(EngineError):  # noqa: N818 - names the condition
    """The engine could not be reached, dropped the connection or answered 5xx."""


class EngineTimeout(EngineError):  # noqa: N818
    """The engine did not answer within the request timeout."""


class EngineRequestError(EngineError):
    """The engine rejected the request (4xx): retrying the same request cannot help."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(f"engine returned HTTP {status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


class EngineInvalidResponse(EngineError):  # noqa: N818
    """The engine answered with something that does not match the contract."""


@dataclass(frozen=True)
class ProviderRequest:
    language: str | None
    word_timestamps: bool
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class EngineHealth:
    ok: bool
    detail: str | None = None
    model: str | None = None
    info: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class EngineDescription:
    engine: str
    model: str | None
    model_version: str | None
    capabilities: EngineCapabilities


# Called with (processed_seconds, total_seconds or None) as the engine reports progress.
ProgressCallback = Callable[[float, float | None], Awaitable[None]]


class TranscriptionProvider(Protocol):
    name: str

    async def health(self) -> EngineHealth: ...

    async def describe(self) -> EngineDescription: ...

    async def transcribe(
        self,
        audio: Path,
        request: ProviderRequest,
        *,
        on_progress: ProgressCallback | None = None,
    ) -> RawTranscription: ...
