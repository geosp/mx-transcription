"""Small media fixtures generated with FFmpeg at test time (nothing binary is committed)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

requires_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="needs ffmpeg and ffprobe",
)


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", *args], check=True)


def sine(path: Path, seconds: float = 2.0, rate: int = 44100, channels: int = 2) -> Path:
    """A stereo 44.1 kHz tone in whatever container `path`'s extension implies."""
    _ffmpeg(
        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate={rate}:duration={seconds}",
        "-ac", str(channels), str(path),
    )  # fmt: skip
    return path


def video_with_audio(path: Path, seconds: float = 2.0) -> Path:
    _ffmpeg(
        "-f", "lavfi", "-i", f"testsrc=size=160x120:rate=10:duration={seconds}",
        "-f", "lavfi", "-i", f"sine=frequency=330:duration={seconds}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path),
    )  # fmt: skip
    return path


def video_without_audio(path: Path, seconds: float = 1.0) -> Path:
    _ffmpeg(
        "-f", "lavfi", "-i", f"testsrc=size=160x120:rate=10:duration={seconds}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path),
    )  # fmt: skip
    return path


def wav_bytes(tmp_path: Path, seconds: float = 1.0) -> bytes:
    return sine(tmp_path / "upload.wav", seconds=seconds).read_bytes()
