"""Inspect and normalize media with FFprobe and FFmpeg.

`probe_media()` is strict: unreadable media, a container outside the allowlist, or a
file without an audio stream raises `MediaInvalidError`. MxWhisper's
`AudioFileService.extract_metadata` (00d5f45), which this adapts, swallowed every
ffprobe failure and returned `None`s, so broken uploads reached Whisper.

Both tools run with `-protocol_whitelist file`, and the container must be one of
`ALLOWED_DEMUXERS`, so an uploaded playlist (HLS, concat) can never make FFmpeg open a
URL or another local file.

`normalize_audio()` writes the engine input: the first audio stream, downmixed to mono,
resampled to 16 kHz, as 16-bit FLAC (lossless and about half the size of WAV).
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from mx_transcription.media.subproc import run_command

NORMALIZED_SAMPLE_RATE = 16000
NORMALIZED_CHANNELS = 1
NORMALIZED_FORMAT = "flac"

ALLOWED_DEMUXERS = frozenset(
    {
        "wav", "w64", "aiff", "caf", "mp3", "flac", "ogg", "aac", "mov", "mp4", "m4a", "3gp",
        "3g2", "mj2", "matroska", "webm", "avi", "asf", "mpeg", "mpegts",
    }
)  # fmt: skip


class MediaInvalidError(ValueError):
    """The media cannot be transcribed (unreadable, unsupported or without audio)."""


class MediaToolError(RuntimeError):
    """FFmpeg failed on media that probed as valid (an environment fault)."""


@dataclass(frozen=True)
class MediaInfo:
    format_name: str
    duration_seconds: float | None
    has_video: bool
    audio_streams: int
    audio_codec: str | None
    sample_rate: int | None
    channels: int | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def scrub_paths(text: str, *paths: Path) -> str:
    """Tool output with local paths replaced by bare file names (it reaches API clients)."""
    for path in paths:
        text = text.replace(f"file:{path}", path.name).replace(str(path), path.name)
    return text


def _float(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result > 0 else None


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def parse_ffprobe(payload: dict[str, Any]) -> MediaInfo:
    fmt = payload.get("format") or {}
    streams = payload.get("streams") or []
    format_name = str(fmt.get("format_name") or "")
    names = {name.strip() for name in format_name.split(",") if name.strip()}
    if not names or not names <= ALLOWED_DEMUXERS:
        raise MediaInvalidError(f"unsupported container format {format_name or 'unknown'!r}")
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    video = [
        s
        for s in streams
        if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")
    ]
    if not audio:
        raise MediaInvalidError("media has no audio stream")
    first = audio[0]
    duration = _float(fmt.get("duration"))
    if duration is None:
        durations = [d for d in (_float(s.get("duration")) for s in audio) if d is not None]
        duration = max(durations) if durations else None
    return MediaInfo(
        format_name=format_name,
        duration_seconds=duration,
        has_video=bool(video),
        audio_streams=len(audio),
        audio_codec=first.get("codec_name"),
        sample_rate=_int(first.get("sample_rate")),
        channels=_int(first.get("channels")),
    )


async def probe_media(path: Path, *, timeout_sec: float = 60.0) -> MediaInfo:
    result = await run_command(
        [
            "ffprobe",
            "-v", "error",
            "-protocol_whitelist", "file",
            "-print_format", "json",
            "-show_format",
            "-show_streams",
            f"file:{path}",
        ],
        timeout_sec=timeout_sec,
    )  # fmt: skip
    if result.returncode != 0:
        detail = scrub_paths(result.stderr_text(300), path) or "ffprobe failed"
        raise MediaInvalidError(f"media could not be read: {detail}")
    try:
        payload = json.loads(result.stdout or b"{}")
    except ValueError as exc:
        raise MediaInvalidError("media could not be read: ffprobe gave no JSON") from exc
    return parse_ffprobe(payload)


async def normalize_audio(src: Path, dest: Path, *, timeout_sec: float = 1800.0) -> None:
    """Write `src`'s first audio stream to `dest` as 16 kHz mono 16-bit FLAC."""
    result = await run_command(
        [
            "ffmpeg",
            "-nostdin", "-hide_banner", "-loglevel", "error",
            "-protocol_whitelist", "file",
            "-i", f"file:{src}",
            "-map", "0:a:0",
            "-vn", "-sn", "-dn",
            "-ac", str(NORMALIZED_CHANNELS),
            "-ar", str(NORMALIZED_SAMPLE_RATE),
            "-sample_fmt", "s16",
            "-c:a", "flac",
            "-f", "flac",
            "-y", f"file:{dest}",
        ],
        timeout_sec=timeout_sec,
    )  # fmt: skip
    if result.returncode != 0:
        raise MediaToolError(
            f"audio normalization failed: {scrub_paths(result.stderr_text(500), src, dest)}"
        )
