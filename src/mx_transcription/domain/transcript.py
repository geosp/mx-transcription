"""The canonical transcript: a versioned, provider-independent record of one transcription.

Every artifact (JSON, TXT, SRT, VTT) is rendered from this model, and downstream
consumers such as mx-knowledge read it as the source of truth. Rules it keeps:

- **Nothing is invented.** Timestamps, words, probabilities, speakers and language come
  only from the provider. A value the provider did not produce is `null`, and
  `features` says why (`not_requested`, `unsupported` or `not_produced`).
- **Text is preserved.** `text` is the provider's segment texts joined the way the
  provider spaced them; no semantic processing touches it. `char_start`/`char_end`
  locate each segment inside `text`, so a consumer can anchor a span of text to the
  recording's timeline.
- **Stable ids.** Segment `id` is `seg-000001`, `seg-000002`, ... in time order; the same
  transcript always yields the same ids.
- **Schema evolution.** `schema_version` changes in its minor part for additive fields
  and in its major part for anything else; readers ignore unknown fields.

Speaker fields hold diarization labels (`SPEAKER_00`), never identities: diarization
says that two turns share a voice, not whose voice it is.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = "1.0"
PIPELINE_VERSION = "mx-transcription/0.1"

# Whisper-family engines can end the last segment past the decoded duration (seen: 6 s on
# 504 s of audio, from the padded final window). That end is kept as reported and noted
# as a warning; only a segment that starts after the audio ends is treated as broken.
START_TOLERANCE_SEC = 1.0
ORDER_TOLERANCE_SEC = 0.05
WORD_TOLERANCE_SEC = 0.5

FeatureState = Literal["present", "not_requested", "unsupported", "not_produced"]
LanguageSource = Literal["requested", "detected"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Word(_Model):
    text: str
    start_seconds: float
    end_seconds: float
    probability: float | None = Field(default=None, description="As reported by the engine.")


class Segment(_Model):
    id: str
    index: int
    start_seconds: float
    end_seconds: float
    text: str
    char_start: int = Field(description="Offset of this segment's text in `text`.")
    char_end: int = Field(description="Exclusive end offset in `text`.")
    speaker: str | None = Field(default=None, description="Diarization label, not an identity.")
    words: list[Word] | None = Field(
        default=None, description="`null` when word timestamps are not present."
    )
    engine_metadata: dict[str, Any] = Field(
        default_factory=dict,
        description="Engine-reported per-segment values (for example `avg_logprob`).",
    )


class SourceInfo(_Model):
    filename: str
    content_type: str | None
    size_bytes: int
    sha256: str
    duration_seconds: float | None
    format_name: str | None = None
    has_video: bool = False
    audio_codec: str | None = None


class AudioInfo(_Model):
    """The normalized audio actually sent to the engine."""

    format: str
    sample_rate: int
    channels: int
    sha256: str
    duration_seconds: float | None


class EngineInfo(_Model):
    name: str
    provider: str
    model: str | None
    model_version: str | None = None


class RequestInfo(_Model):
    language: str | None
    word_timestamps: bool
    options: dict[str, Any] = Field(default_factory=dict)


class LanguageDetection(_Model):
    source: LanguageSource
    probability: float | None = None


class Features(_Model):
    segment_timestamps: FeatureState
    word_timestamps: FeatureState
    speaker_labels: FeatureState


class Processing(_Model):
    pipeline_version: str = PIPELINE_VERSION
    started_at: datetime | None = None
    completed_at: datetime
    inference_seconds: float | None = None
    warnings: list[str] = Field(default_factory=list)


class Stats(_Model):
    segment_count: int
    word_count: int | None
    character_count: int


class Transcript(_Model):
    schema_version: str = SCHEMA_VERSION
    transcription_id: str
    source: SourceInfo
    audio: AudioInfo
    engine: EngineInfo
    request: RequestInfo
    language: str | None
    language_detection: LanguageDetection | None
    text: str
    segments: list[Segment]
    features: Features
    processing: Processing
    stats: Stats


# -- Provider-neutral input -------------------------------------------------------------


class RawWord(_Model):
    text: str
    start: float
    end: float
    probability: float | None = None


class RawSegment(_Model):
    start: float
    end: float
    text: str
    words: list[RawWord] | None = None
    speaker: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class RawTranscription(_Model):
    """What a provider returned, already mapped out of its wire format."""

    language: str | None
    language_probability: float | None = None
    duration_seconds: float | None = None
    segments: list[RawSegment]
    model: str | None = None
    model_version: str | None = None
    inference_seconds: float | None = None


class TranscriptValidationError(ValueError):
    """The provider's result breaks an invariant the canonical transcript guarantees."""


def segment_id(index: int) -> str:
    return f"seg-{index + 1:06d}"


def _finite(value: float, what: str) -> None:
    if not math.isfinite(value):
        raise TranscriptValidationError(f"{what} is not a finite number")


def check_raw(raw: RawTranscription, *, duration: float | None) -> list[str]:
    """Raise on broken segment timing; return warnings for tolerable irregularities."""
    warnings: list[str] = []
    previous_start = 0.0
    reordered = False
    for position, seg in enumerate(raw.segments):
        name = f"segment {position}"
        _finite(seg.start, f"{name} start")
        _finite(seg.end, f"{name} end")
        if seg.start < 0:
            raise TranscriptValidationError(f"{name} starts before 0 s")
        if seg.end < seg.start:
            raise TranscriptValidationError(f"{name} ends before it starts")
        if seg.start + ORDER_TOLERANCE_SEC < previous_start:
            reordered = True
        previous_start = max(previous_start, seg.start)
        if duration is not None and seg.start > duration + START_TOLERANCE_SEC:
            raise TranscriptValidationError(
                f"{name} starts at {seg.start:.3f} s, after the audio's {duration:.3f} s"
            )
        if duration is not None and seg.end > duration:
            warnings.append(
                f"{name} ends {seg.end - duration:.3f} s past the audio duration (kept as reported)"
            )
        for wpos, word in enumerate(seg.words or []):
            _finite(word.start, f"{name} word {wpos} start")
            _finite(word.end, f"{name} word {wpos} end")
            if word.end < word.start:
                raise TranscriptValidationError(f"{name} word {wpos} ends before it starts")
            if (
                word.start + WORD_TOLERANCE_SEC < seg.start
                or word.end > seg.end + WORD_TOLERANCE_SEC
            ):
                warnings.append(f"{name} word {wpos} lies outside its segment's time range")
    if reordered:
        warnings.append("engine returned segments out of time order; they were sorted by start")
    return warnings


def _join(parts: Sequence[str]) -> tuple[str, list[tuple[int, int]]]:
    """Join raw texts the way the engine spaced them; return text and each part's span.

    Whisper-style segment texts carry their own leading space ("  Hello") in spaced
    languages and none in Chinese or Japanese. A part starting with whitespace is
    separated from the previous one by a single space; others are appended directly.
    """
    text = ""
    spans: list[tuple[int, int]] = []
    for raw in parts:
        piece = raw.strip()
        if text and piece and raw[:1].isspace():
            text += " "
        start = len(text)
        text += piece
        spans.append((start, len(text)))
    return text, spans


def build_transcript(
    raw: RawTranscription,
    *,
    transcription_id: str,
    source: SourceInfo,
    audio: AudioInfo,
    engine: EngineInfo,
    request: RequestInfo,
    word_timestamps_supported: bool,
    diarization_supported: bool,
    started_at: datetime | None,
    completed_at: datetime,
    extra_warnings: Sequence[str] = (),
) -> Transcript:
    """Map a provider result onto the canonical transcript, validating it first."""
    duration = audio.duration_seconds if audio.duration_seconds is not None else None
    warnings = [*extra_warnings, *check_raw(raw, duration=duration)]
    ordered = sorted(enumerate(raw.segments), key=lambda item: (item[1].start, item[0]))
    text, spans = _join([seg.text for _, seg in ordered])

    segments: list[Segment] = []
    word_count = 0
    any_words = False
    for index, ((_, seg), (char_start, char_end)) in enumerate(zip(ordered, spans, strict=True)):
        words: list[Word] | None = None
        if seg.words is not None:
            any_words = True
            words = [
                Word(
                    text=w.text.strip(),
                    start_seconds=w.start,
                    end_seconds=w.end,
                    probability=w.probability,
                )
                for w in seg.words
            ]
            word_count += len(words)
        segments.append(
            Segment(
                id=segment_id(index),
                index=index,
                start_seconds=seg.start,
                end_seconds=seg.end,
                text=text[char_start:char_end],
                char_start=char_start,
                char_end=char_end,
                speaker=seg.speaker,
                words=words,
                engine_metadata=dict(seg.metadata),
            )
        )

    if not request.word_timestamps:
        word_state: FeatureState = "not_requested"
    elif not word_timestamps_supported:
        word_state = "unsupported"
    else:
        word_state = "present" if any_words else "not_produced"
    any_speakers = any(seg.speaker is not None for seg in segments)
    speaker_state: FeatureState = (
        "present" if any_speakers else ("not_requested" if diarization_supported else "unsupported")
    )

    if request.language is not None:
        language: str | None = request.language
        detection: LanguageDetection | None = LanguageDetection(source="requested")
        if raw.language and raw.language != request.language:
            warnings.append(
                f"engine reported language {raw.language!r} for requested {request.language!r}"
            )
    elif raw.language:
        language = raw.language
        detection = LanguageDetection(source="detected", probability=raw.language_probability)
    else:
        language, detection = None, None
        warnings.append("engine reported no language")

    return Transcript(
        transcription_id=transcription_id,
        source=source,
        audio=audio,
        engine=engine.model_copy(
            update={"model": raw.model or engine.model, "model_version": raw.model_version}
        ),
        request=request,
        language=language,
        language_detection=detection,
        text=text,
        segments=segments,
        features=Features(
            segment_timestamps="present" if segments else "not_produced",
            word_timestamps=word_state,
            speaker_labels=speaker_state,
        ),
        processing=Processing(
            started_at=started_at,
            completed_at=completed_at,
            inference_seconds=raw.inference_seconds,
            warnings=warnings,
        ),
        stats=Stats(
            segment_count=len(segments),
            word_count=word_count if any_words else None,
            character_count=len(text),
        ),
    )
