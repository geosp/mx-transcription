"""Render the canonical transcript as JSON, plain text, SubRip (SRT) and WebVTT.

Every format is generated from `Transcript`, never from a provider's raw output.
Subtitles have one cue per non-empty segment, with the segment's own timestamps.

SRT rendering is adapted from MxWhisper `app/utils/srt.py` (00d5f45). Changes: times
are rounded to whole milliseconds before being split into fields (the original
truncated float remainders, so 1.001 s became `00:00:01,000`), empty segments produce
no cue, and blank lines inside a cue's text are collapsed because they would end the
cue early. WebVTT is new and escapes `&`, `<` and `-->` as the WebVTT spec requires.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from mx_transcription.domain.transcript import Segment, Transcript

ArtifactFormat = Literal["json", "txt", "srt", "vtt"]
ARTIFACT_FORMATS: tuple[ArtifactFormat, ...] = ("json", "txt", "srt", "vtt")


@dataclass(frozen=True)
class FormatSpec:
    extension: str
    content_type: str
    render: Callable[[Transcript], str]


def _milliseconds(seconds: float) -> int:
    return max(0, round(seconds * 1000))


def format_timestamp(seconds: float, *, separator: str = ",") -> str:
    """`HH:MM:SS,mmm` (SRT) or, with `separator="."`, `HH:MM:SS.mmm` (WebVTT)."""
    total_ms = _milliseconds(seconds)
    hours, rest = divmod(total_ms, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    secs, millis = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}{separator}{millis:03d}"


def _cue_text(text: str) -> str:
    return re.sub(r"\n\s*\n+", "\n", text.strip())


def _cues(transcript: Transcript) -> list[Segment]:
    return [segment for segment in transcript.segments if segment.text.strip()]


def render_srt(transcript: Transcript) -> str:
    lines: list[str] = []
    for number, segment in enumerate(_cues(transcript), start=1):
        lines.append(str(number))
        lines.append(
            f"{format_timestamp(segment.start_seconds)} --> {format_timestamp(segment.end_seconds)}"
        )
        lines.append(_cue_text(segment.text))
        lines.append("")
    return "\n".join(lines)


def _vtt_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def render_vtt(transcript: Transcript) -> str:
    lines = ["WEBVTT", ""]
    for segment in _cues(transcript):
        start = format_timestamp(segment.start_seconds, separator=".")
        end = format_timestamp(segment.end_seconds, separator=".")
        lines.append(segment.id)
        lines.append(f"{start} --> {end}")
        lines.append(_vtt_escape(_cue_text(segment.text)))
        lines.append("")
    return "\n".join(lines)


def render_txt(transcript: Transcript) -> str:
    return transcript.text + "\n" if transcript.text else ""


def render_json(transcript: Transcript) -> str:
    return json.dumps(transcript.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n"


FORMATS: dict[ArtifactFormat, FormatSpec] = {
    "json": FormatSpec("json", "application/json", render_json),
    "txt": FormatSpec("txt", "text/plain; charset=utf-8", render_txt),
    "srt": FormatSpec("srt", "application/x-subrip; charset=utf-8", render_srt),
    "vtt": FormatSpec("vtt", "text/vtt; charset=utf-8", render_vtt),
}


def render(fmt: ArtifactFormat, transcript: Transcript) -> bytes:
    return FORMATS[fmt].render(transcript).encode("utf-8")
