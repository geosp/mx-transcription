"""The engine result as stored between the transcription and finalize activities.

`transcribe_audio` writes it to `jobs/<id>/work/engine-result.json` as soon as the
engine answers. A retried activity (or a retried workflow step after a worker crash)
finds it, checks that its `fingerprint` matches the same audio and request, and skips
the engine call, so finished inference is never repeated.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from pydantic import BaseModel, ConfigDict

from mx_transcription.domain.transcript import RawTranscription
from mx_transcription.transcription.capabilities import EngineCapabilities

ENVELOPE_VERSION = "1"


def request_fingerprint(
    *,
    audio_sha256: str,
    engine: str,
    language: str | None,
    word_timestamps: bool,
    options: dict[str, Any],
) -> str:
    canonical = json.dumps(
        {
            "audio": audio_sha256,
            "engine": engine,
            "language": language,
            "options": options,
            "word_timestamps": word_timestamps,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


class EngineResult(BaseModel):
    model_config = ConfigDict(extra="ignore")

    envelope_version: str = ENVELOPE_VERSION
    fingerprint: str
    engine: str
    provider: str
    model: str | None
    model_version: str | None
    capabilities: EngineCapabilities
    raw: RawTranscription
