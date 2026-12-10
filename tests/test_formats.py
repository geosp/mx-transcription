"""TXT, JSON, SRT and WebVTT rendering from the canonical transcript.

The SRT checks keep MxWhisper's layout (`app/utils/srt.py`, 00d5f45): numbered cues,
`HH:MM:SS,mmm --> HH:MM:SS,mmm`, the segment text, a blank line. The expected output
reproduces the first cues of MxWhisper's `tests/data/who_is_jesus_transcript.srt`.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from mx_transcription.domain.transcript import (
    AudioInfo,
    EngineInfo,
    RawSegment,
    RawTranscription,
    RequestInfo,
    SourceInfo,
    Transcript,
    build_transcript,
)
from mx_transcription.formats import format_timestamp, render, render_srt, render_vtt

NOW = datetime(2026, 12, 10, tzinfo=UTC)

# The first three cues of MxWhisper tests/data/who_is_jesus_transcript.srt (00d5f45).
MXWHISPER_SRT = """1
00:00:00,000 --> 00:00:05,759
Today we're asking the question at the very center of the Christian faith, who is Jesus,

2
00:00:05,759 --> 00:00:08,099
according to His own words in the Bible.

3
00:00:08,099 --> 00:00:13,099
This is not just a matter of opinion, it is a matter of eternal life or death.
"""


def transcript(segments: list[tuple[float, float, str]]) -> Transcript:
    return build_transcript(
        RawTranscription(
            language="en",
            segments=[RawSegment(start=s, end=e, text=t) for s, e, t in segments],
        ),
        transcription_id="job",
        source=SourceInfo(
            filename="a.mp3", content_type=None, size_bytes=1, sha256="x", duration_seconds=None
        ),
        audio=AudioInfo(
            format="flac", sample_rate=16000, channels=1, sha256="y", duration_seconds=None
        ),  # fmt: skip
        engine=EngineInfo(name="e", provider="p", model="m"),
        request=RequestInfo(language=None, word_timestamps=False),
        word_timestamps_supported=True,
        diarization_supported=False,
        started_at=None,
        completed_at=NOW,
    )


@pytest.mark.parametrize(
    ("seconds", "srt", "vtt"),
    [
        (0, "00:00:00,000", "00:00:00.000"),
        (5.759, "00:00:05,759", "00:00:05.759"),
        (1.001, "00:00:01,001", "00:00:01.001"),  # MxWhisper truncated this to ,000
        (59.9996, "00:01:00,000", "00:01:00.000"),
        (3725.25, "01:02:05,250", "01:02:05.250"),
        (-0.2, "00:00:00,000", "00:00:00.000"),
    ],
)
def test_timestamps(seconds: float, srt: str, vtt: str) -> None:
    assert format_timestamp(seconds) == srt
    assert format_timestamp(seconds, separator=".") == vtt


def test_srt_matches_mxwhisper_layout() -> None:
    t = transcript(
        [
            (0.0, 5.759, " Today we're asking the question at the very center of the Christian "
                         "faith, who is Jesus,"),
            (5.759, 8.099, " according to His own words in the Bible."),
            (8.099, 13.099, " This is not just a matter of opinion, it is a matter of eternal "
                            "life or death."),
        ]
    )  # fmt: skip
    assert render_srt(t) == MXWHISPER_SRT


def test_empty_segments_make_no_cue_and_blank_lines_collapse() -> None:
    t = transcript([(0, 1, " One"), (1, 2, "  "), (2, 3, " Two\n\nlines")])
    assert render_srt(t) == "1\n00:00:00,000 --> 00:00:01,000\nOne\n\n2\n00:00:02,000 --> " \
        "00:00:03,000\nTwo\nlines\n"  # fmt: skip


def test_vtt_header_ids_and_escaping() -> None:
    t = transcript([(0, 1.5, " a < b & c --> d")])
    assert render_vtt(t) == (
        "WEBVTT\n\nseg-000001\n00:00:00.000 --> 00:00:01.500\na &lt; b &amp; c --&gt; d\n"
    )


def test_txt_and_json() -> None:
    t = transcript([(0, 1, " Hola."), (1, 2, " Adiós.")])
    assert render("txt", t) == "Hola. Adiós.\n".encode()
    body = json.loads(render("json", t))
    assert body["schema_version"] == "1.0" and body["text"] == "Hola. Adiós."
    assert body["segments"][1]["char_start"] == 6
    assert render("txt", transcript([])) == b""
