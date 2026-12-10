"""Cheap upload checks the API can make without FFmpeg: extension and leading bytes.

These reject obviously wrong uploads early (HTTP 422). They are not proof of validity;
the CPU worker probes every file with FFprobe before anything else touches it.
"""

from __future__ import annotations

from mx_transcription.storage.files import UploadRejectedError

ALLOWED_EXTENSIONS: tuple[str, ...] = (
    ".wav", ".mp3", ".flac", ".ogg", ".oga", ".opus", ".m4a", ".aac", ".mp4", ".m4v", ".mov",
    ".webm", ".mkv", ".avi", ".wma", ".wmv", ".aiff", ".aif",
)  # fmt: skip

HEADER_SIZE = 16


def _is_mp3(head: bytes) -> bool:
    return head[:3] == b"ID3" or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0)


def media_kind(head: bytes) -> str | None:
    """A short name for the container the leading bytes announce, or `None`."""
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return "avi"
    if head[:4] == b"fLaC":
        return "flac"
    if head[:4] == b"OggS":
        return "ogg"
    if head[4:8] == b"ftyp":
        return "mp4"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "matroska"
    if head[:4] == b"FORM" and head[8:12] in (b"AIFF", b"AIFC"):
        return "aiff"
    if head[:16] == bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c"):
        return "asf"
    if _is_mp3(head):
        return "mp3"  # also matches ADTS AAC, whose sync word is the same
    return None


def validate_media_header(head: bytes) -> None:
    if media_kind(head) is None:
        raise UploadRejectedError(
            "file is not a supported audio or video format "
            "(WAV, MP3, FLAC, OGG/Opus, MP4/M4A/MOV, WebM/MKV, AVI, AIFF, WMA/WMV)"
        )


def check_filename(filename: str) -> None:
    if (
        not filename
        or "/" in filename
        or "\\" in filename
        or ".." in filename
        or "\x00" in filename
    ):
        raise UploadRejectedError(f"unsafe upload filename: {filename!r}")
    if not filename.lower().endswith(ALLOWED_EXTENSIONS):
        raise UploadRejectedError(
            f"file name must end with one of: {', '.join(ALLOWED_EXTENSIONS)}"
        )
