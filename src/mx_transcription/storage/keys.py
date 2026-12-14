"""Storage keys for a job's objects, and filename sanitizing.

Keys are `/`-separated relative names, never filesystem paths, so the same layout works
for the filesystem store and a future S3-compatible store:

    jobs/<job_id>/source/<sanitized original name>
    jobs/<job_id>/work/audio.flac              normalized audio sent to the engine
    jobs/<job_id>/work/engine-result.json      raw engine result, reused on retries
    jobs/<job_id>/artifacts/transcript.<fmt>   json, txt, srt, vtt

`sanitize_filename` is adapted from MxWhisper `AudioFileService.sanitize_filename`
(00d5f45); MxWhisper's `uploads/user_<id>/YYYY/MM/` paths became per-job keys.
"""

from __future__ import annotations

import os
import re

from mx_transcription.storage.files import UnsafePathError

_SAFE_ID = re.compile(r"^[a-f0-9]{32}$")
_KEY_PART = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$")

NORMALIZED_AUDIO_NAME = "audio.flac"
ENGINE_RESULT_NAME = "engine-result.json"


def sanitize_filename(filename: str, max_length: int = 120) -> str:
    """A single safe path component that keeps the original name readable.

    Directory parts are dropped; characters other than letters, digits, `-` and `_`
    become `_`; the extension keeps only word characters.
    """
    base = filename.replace("\\", "/").rsplit("/", 1)[-1]
    name, ext = os.path.splitext(base)
    name = re.sub(r"[^\w\-]", "_", name, flags=re.ASCII)
    name = re.sub(r"_+", "_", name).strip("._-")[:max_length]
    ext = re.sub(r"[^\w.]", "", ext, flags=re.ASCII).lower()[:16]
    if ext and not re.fullmatch(r"\.\w+", ext):
        ext = ""
    return f"{name or 'source'}{ext}"


def check_job_id(job_id: str) -> str:
    if not _SAFE_ID.fullmatch(job_id):
        raise UnsafePathError(f"invalid job id: {job_id!r}")
    return job_id


def check_key(key: str) -> str:
    """Refuse keys with empty, `.`/`..` or unusual parts, or a leading slash."""
    parts = key.split("/")
    if not key or any(not _KEY_PART.fullmatch(part) or ".." in part for part in parts):
        raise UnsafePathError(f"invalid storage key: {key!r}")
    return key


def job_prefix(job_id: str) -> str:
    return f"jobs/{check_job_id(job_id)}/"


def source_key(job_id: str, filename: str) -> str:
    return f"{job_prefix(job_id)}source/{sanitize_filename(filename)}"


def source_object_key(job_id: str, attempt: int) -> str:
    """The source-object key a given `fetch_media` attempt writes.

    Keyed by Temporal's attempt number so concurrent attempts (e.g. a timed-out zombie
    and its higher-numbered retry) never write the same object path. Whichever attempt
    wins the `set_source` fence owns the recorded key; a losing attempt removes its own
    object, and the recorded key always resolves to the bytes its own `put_file` wrote.
    """
    return f"{job_prefix(job_id)}source/{attempt}"


def normalized_audio_key(job_id: str) -> str:
    return f"{job_prefix(job_id)}work/{NORMALIZED_AUDIO_NAME}"


def engine_result_key(job_id: str) -> str:
    return f"{job_prefix(job_id)}work/{ENGINE_RESULT_NAME}"


def artifact_key(job_id: str, extension: str) -> str:
    return f"{job_prefix(job_id)}artifacts/transcript.{extension}"
