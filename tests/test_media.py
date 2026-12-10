"""Upload sniffing, FFprobe parsing, real probing/normalization, and subprocess safety."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from mx_transcription.media.probe import (
    MediaInvalidError,
    normalize_audio,
    parse_ffprobe,
    probe_media,
)
from mx_transcription.media.sniff import check_filename, media_kind, validate_media_header
from mx_transcription.media.subproc import SubprocessTimeoutError, run_command
from mx_transcription.storage.files import UploadRejectedError
from tests.media import requires_ffmpeg, sine, video_with_audio, video_without_audio


@pytest.mark.parametrize(
    ("head", "kind"),
    [
        (b"RIFF\x00\x00\x00\x00WAVEfmt ", "wav"),
        (b"ID3\x04\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00", "mp3"),
        (b"\xff\xfb\x90\x00" + b"\x00" * 12, "mp3"),
        (b"fLaC\x00\x00\x00\x22" + b"\x00" * 8, "flac"),
        (b"OggS\x00\x02" + b"\x00" * 10, "ogg"),
        (b"\x00\x00\x00\x20ftypisom" + b"\x00" * 4, "mp4"),
        (b"\x1a\x45\xdf\xa3" + b"\x00" * 12, "matroska"),
        (b"%PDF-1.7\n" + b"\x00" * 7, None),
        (b"<html><body>hi", None),
    ],
)
def test_media_kind(head: bytes, kind: str | None) -> None:
    assert media_kind(head) == kind
    if kind is None:
        with pytest.raises(UploadRejectedError):
            validate_media_header(head)


@pytest.mark.parametrize("name", ["../a.mp3", "a/b.mp3", "a.exe", "", "a.mp3\x00.txt"])
def test_bad_filenames(name: str) -> None:
    with pytest.raises(UploadRejectedError):
        check_filename(name)


def test_parse_ffprobe() -> None:
    info = parse_ffprobe(
        {
            "format": {"format_name": "mov,mp4,m4a,3gp,3g2,mj2", "duration": "12.5"},
            "streams": [
                {"codec_type": "video", "codec_name": "h264"},
                {"codec_type": "audio", "codec_name": "aac", "sample_rate": "48000",
                 "channels": 2},
            ],
        }
    )  # fmt: skip
    assert (info.duration_seconds, info.has_video, info.audio_codec, info.sample_rate) == (
        12.5, True, "aac", 48000
    )  # fmt: skip
    cover_art = parse_ffprobe(
        {
            "format": {"format_name": "mp3"},
            "streams": [
                {"codec_type": "audio", "codec_name": "mp3", "duration": "3.0"},
                {"codec_type": "video", "disposition": {"attached_pic": 1}},
            ],
        }
    )
    assert cover_art.has_video is False and cover_art.duration_seconds == 3.0
    with pytest.raises(MediaInvalidError, match="no audio stream"):
        parse_ffprobe({"format": {"format_name": "mp4"}, "streams": [{"codec_type": "video"}]})
    with pytest.raises(MediaInvalidError, match="unsupported container"):
        parse_ffprobe({"format": {"format_name": "hls"}, "streams": [{"codec_type": "audio"}]})


@requires_ffmpeg
async def test_probe_and_normalize_audio(tmp_path: Path) -> None:
    source = sine(tmp_path / "tone.mp3", seconds=2.0)
    info = await probe_media(source)
    assert info.format_name == "mp3" and info.channels == 2 and not info.has_video
    out = tmp_path / "out.flac"
    await normalize_audio(source, out)
    normalized = await probe_media(out)
    assert normalized.format_name == "flac"
    assert (normalized.sample_rate, normalized.channels) == (16000, 1)
    assert normalized.duration_seconds == pytest.approx(2.0, abs=0.1)


@requires_ffmpeg
async def test_video_audio_is_extracted(tmp_path: Path) -> None:
    source = video_with_audio(tmp_path / "clip.mp4")
    info = await probe_media(source)
    assert info.has_video and info.audio_codec == "aac"
    out = tmp_path / "out.flac"
    await normalize_audio(source, out)
    assert (await probe_media(out)).has_video is False


@requires_ffmpeg
async def test_invalid_media(tmp_path: Path) -> None:
    with pytest.raises(MediaInvalidError, match="no audio stream"):
        await probe_media(video_without_audio(tmp_path / "silent.mp4"))
    corrupt = tmp_path / "corrupt.mp3"
    corrupt.write_bytes(b"ID3" + b"\x00" * 64)
    with pytest.raises(MediaInvalidError) as caught:
        await probe_media(corrupt)
    assert str(tmp_path) not in str(caught.value)


async def test_subprocess_timeout_kills_the_process_group(tmp_path: Path) -> None:
    marker = tmp_path / "child-alive"
    script = f"sleep 5 & wait; touch {marker}"
    started = time.monotonic()
    with pytest.raises(SubprocessTimeoutError):
        await run_command(["sh", "-c", script], timeout_sec=0.3)
    assert time.monotonic() - started < 3
    await asyncio.sleep(0.2)
    assert not marker.exists()


async def test_subprocess_cancellation_kills_the_child(tmp_path: Path) -> None:
    marker = tmp_path / "done"
    task = asyncio.create_task(
        run_command(["sh", "-c", f"sleep 2; touch {marker}"], timeout_sec=10)
    )
    await asyncio.sleep(0.2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(2.2)
    assert not marker.exists()


async def test_subprocess_output_and_status() -> None:
    result = await run_command(["sh", "-c", "echo out; echo err >&2; exit 3"], timeout_sec=5)
    assert (result.returncode, result.stdout, result.stderr_text()) == (3, b"out\n", "err")
