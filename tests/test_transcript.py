"""Canonical transcript: text preservation, char offsets, ids, features and validation."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from mx_transcription.domain.transcript import (
    AudioInfo,
    EngineInfo,
    RawSegment,
    RawTranscription,
    RawWord,
    RequestInfo,
    SourceInfo,
    Transcript,
    TranscriptValidationError,
    build_transcript,
)

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def raw(*segments: RawSegment, language: str | None = "es", **kw: Any) -> RawTranscription:
    return RawTranscription(language=language, segments=list(segments), **kw)


def seg(start: float, end: float, text: str, words: list[RawWord] | None = None) -> RawSegment:
    return RawSegment(start=start, end=end, text=text, words=words)


def build(
    result: RawTranscription,
    *,
    duration: float | None = 10.0,
    language: str | None = None,
    word_timestamps: bool = False,
    word_supported: bool = True,
) -> Transcript:
    return build_transcript(
        result,
        transcription_id="job1",
        source=SourceInfo(
            filename="lecture.mp4",
            content_type="video/mp4",
            size_bytes=10,
            sha256="s" * 64,
            duration_seconds=duration,
            has_video=True,
        ),  # fmt: skip
        audio=AudioInfo(
            format="flac", sample_rate=16000, channels=1, sha256="a" * 64, duration_seconds=duration
        ),
        engine=EngineInfo(name="faster-whisper", provider="http-stt-v1", model="small"),
        request=RequestInfo(language=language, word_timestamps=word_timestamps),
        word_timestamps_supported=word_supported,
        diarization_supported=False,
        started_at=NOW,
        completed_at=NOW,
    )


def test_text_keeps_engine_spacing_and_offsets_locate_segments() -> None:
    t = build(raw(seg(0, 2, " Hola a todos."), seg(2, 4, " ¿Cómo están?"), seg(4, 5, "")))
    assert t.text == "Hola a todos. ¿Cómo están?"
    for s in t.segments:
        assert t.text[s.char_start : s.char_end] == s.text
    assert [s.id for s in t.segments] == ["seg-000001", "seg-000002", "seg-000003"]
    assert t.segments[2].text == "" and t.segments[2].char_start == t.segments[2].char_end


def test_unspaced_languages_are_not_given_spaces() -> None:
    t = build(raw(seg(0, 1, "你好。"), seg(1, 2, "世界。"), language="zh"))
    assert t.text == "你好。世界。"


def test_segments_are_ordered_by_time_with_stable_ids() -> None:
    t = build(raw(seg(3, 4, " B"), seg(0, 1, " A")))
    assert [s.text for s in t.segments] == ["A", "B"]
    assert t.segments[0].id == "seg-000001"
    assert "sorted by start" in t.processing.warnings[0]


def test_detected_and_requested_language() -> None:
    detected = build(raw(seg(0, 1, " x"), language="pt", language_probability=0.8))
    assert detected.language == "pt"
    assert detected.language_detection is not None
    assert detected.language_detection.source == "detected"
    assert detected.language_detection.probability == 0.8

    requested = build(raw(seg(0, 1, " x"), language="es"), language="es")
    assert requested.language_detection is not None
    assert requested.language_detection.source == "requested"
    assert requested.processing.warnings == []

    mismatch = build(raw(seg(0, 1, " x"), language="en"), language="es")
    assert mismatch.language == "es"
    assert "engine reported language 'en'" in mismatch.processing.warnings[0]


def test_missing_language_is_null_not_invented() -> None:
    t = build(raw(seg(0, 1, " x"), language=None))
    assert t.language is None and t.language_detection is None
    assert "engine reported no language" in t.processing.warnings


def test_word_feature_states() -> None:
    words = [RawWord(text=" Hola", start=0.0, end=0.4, probability=0.9)]
    present = build(raw(seg(0, 1, " Hola", words)), word_timestamps=True)
    assert present.features.word_timestamps == "present"
    assert present.segments[0].words is not None
    assert present.segments[0].words[0].text == "Hola"
    assert present.stats.word_count == 1

    not_requested = build(raw(seg(0, 1, " Hola")))
    assert not_requested.features.word_timestamps == "not_requested"
    assert not_requested.segments[0].words is None and not_requested.stats.word_count is None

    unsupported = build(raw(seg(0, 1, " Hola")), word_timestamps=True, word_supported=False)
    assert unsupported.features.word_timestamps == "unsupported"

    not_produced = build(raw(seg(0, 1, " Hola")), word_timestamps=True)
    assert not_produced.features.word_timestamps == "not_produced"
    assert not_produced.features.speaker_labels == "unsupported"


@pytest.mark.parametrize(
    ("segments", "message"),
    [
        ([seg(-0.5, 1, " x")], "starts before 0"),
        ([seg(2, 1, " x")], "ends before it starts"),
        ([seg(5, 6, " a"), seg(1, 2, " b")], None),  # reordered, not an error
        ([seg(10.5, 13, " x")], None),  # ends past the audio: a warning, not an error
        ([seg(12, 13, " x")], "after the audio"),
        ([seg(0, float("nan"), " x")], "not a finite"),
    ],
)
def test_validation(segments: list[RawSegment], message: str | None) -> None:
    if message is None:
        build(raw(*segments))
        return
    with pytest.raises(TranscriptValidationError, match=message):
        build(raw(*segments))


def test_small_overruns_are_warnings() -> None:
    words = [RawWord(text=" late", start=0.5, end=2.0)]
    t = build(raw(seg(0, 16.0, " x", words)), duration=10.0, word_timestamps=True)
    assert any("6.000 s past the audio duration" in w for w in t.processing.warnings)
    assert t.segments[0].end_seconds == 16.0  # kept as the engine reported it
    assert any("outside its segment" in w for w in t.processing.warnings) is False
    t2 = build(raw(seg(0, 1.0, " x", words)), word_timestamps=True)
    assert any("outside its segment" in w for w in t2.processing.warnings)


def test_engine_model_comes_from_the_result() -> None:
    t = build(raw(seg(0, 1, " x"), model="large-v3", model_version="abc"))
    assert t.engine.model == "large-v3" and t.engine.model_version == "abc"
    assert t.schema_version == "1.0"
    assert Transcript.model_validate_json(t.model_dump_json()) == t
