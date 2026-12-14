"""yt-dlp wrapper: one URL in, one capped media stream out.

Import boundaries on purpose: `yt_dlp` is imported at module level (this whole project
is the yt-dlp boundary), and nothing here knows about Temporal, PostgreSQL, job records,
MCP or mx-knowledge.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError, sanitized_Request

from mx_fetcher_yt_dlp.guard import RefusedAddressError, check_host

# Content-type is derived from the chosen container; the core independently enforces its
# own media extension allowlist (media/sniff.py) on the streamed file, so this service
# only needs the container->MIME map for the response header.
_EXT_MIME = {
    ".wav": "audio/wav", ".mp3": "audio/mpeg", ".flac": "audio/flac", ".ogg": "audio/ogg",
    ".oga": "audio/ogg", ".opus": "audio/ogg", ".m4a": "audio/mp4", ".aac": "audio/aac",
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime",
    ".webm": "audio/webm", ".mkv": "video/x-matroska", ".avi": "video/x-msvideo",
    ".wma": "audio/x-ms-wma", ".wmv": "video/x-ms-wmv", ".aiff": "audio/aiff",
    ".aif": "audio/aiff",
}  # fmt: skip
_EXT_REMAP = {"m4s": "m4a"}  # DASH segment label for the same m4a container
_CHUNK = 64 * 1024
_UNAVAILABLE_HINTS = (
    "private video",
    "members-only",
    "log in",
    "login",
    "authentication",
    "account",
    "not available",
    "no longer",
    "removed",
    "geo",
    "country",
    "age",
    "copyright",
)


class FetchError(Exception):
    """A stable fetch failure: one of the codes in the README."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code


@dataclass(frozen=True)
class MediaHead:
    filename: str
    content_type: str
    duration_seconds: float | None


def _safe_filename(title: str, ext: str) -> str:
    base = re.sub(r"[^\w\-. ()\[\]]+", "_", title or "media").strip(" ._")[:120] or "media"
    base = base.replace("..", "_")
    ext = _EXT_REMAP.get(ext.lower(), ext.lower())
    if not ext.startswith("."):
        ext = f".{ext}"
    return f"{base}{ext[:16]}"


def _classify(exc: BaseException) -> FetchError:
    msg = str(exc).lower()
    if "unsupported url" in msg or "no formats" in msg or "not supported" in msg:
        return FetchError("unsupported_url", msg[:300])
    return FetchError("unavailable", msg[:300])


def _is_playlist(info: dict[str, Any]) -> bool:
    """Whether `extract_info` handed back a playlist rather than one media item.

    `noplaylist=True` already reduces a `watch?v=..&list=..` URL to its single video (the
    one-audio-per-URL case we want), so anything still shaped like a playlist here is a
    genuine playlist to refuse. Check the several forms yt-dlp uses so a version that sets
    `type` instead of `_type`, or returns a processed `entries` list, cannot slip through.
    """
    if info.get("_type") == "playlist" or info.get("type") == "playlist":
        return True
    entries = info.get("entries")
    return isinstance(entries, (list, tuple)) and len(entries) > 1


def _select_format(info: dict[str, Any]) -> dict[str, Any]:
    formats = [f for f in info.get("formats") or [] if f.get("url")]
    if not formats and info.get("url"):
        # Some yt-dlp versions put a direct file only on the info dict itself.
        formats = [{"url": info["url"], "ext": info.get("ext") or "mp4"}]

    def audio_only(fmt: dict[str, Any]) -> bool:
        vcodec = fmt.get("vcodec") or "none"
        video_ext = fmt.get("video_ext") or "none"
        return vcodec == "none" and video_ext == "none"

    def has_audio(fmt: dict[str, Any]) -> bool:
        # A direct single file carries sparse metadata: no codec fields at all, and the
        # container may be labeled as video (`.ogg` on Wikimedia). With no video codec it
        # is the media itself, so offer it; the core's probe is the real audio check.
        if fmt.get("acodec") is None and fmt.get("vcodec") in (None, "none"):
            return True
        return audio_only(fmt) or (fmt.get("acodec") or "none") != "none"

    pool = [f for f in formats if has_audio(f)]
    candidates = [f for f in pool if audio_only(f)] or pool

    def rate(fmt: dict[str, Any]) -> float:
        return float(fmt.get("tbr") or fmt.get("abr") or fmt.get("vbr") or 0.0)

    if not candidates:
        raise FetchError("unsupported_url", "no downloadable media with audio")
    return max(candidates, key=rate)


class YtDlpBackend:
    """Streams the best audio-only representation of one URL, with hard caps."""

    def __init__(self, timeout_sec: float = 1800.0) -> None:
        self.timeout_sec = timeout_sec

    def open(
        self, url: str, *, max_bytes: int, max_duration_seconds: float
    ) -> tuple[MediaHead, Iterator[bytes]]:
        scheme = url.split(":", 1)[0].lower()
        if scheme not in ("http", "https"):
            raise FetchError("refused_address", f"scheme {scheme!r} is not allowed")
        host = re.sub(r"^https?://", "", url).split("/", 1)[0].split("@")[-1].split(":")[0]
        try:
            check_host(host)
        except RefusedAddressError as exc:
            raise FetchError("refused_address", str(exc)) from exc

        deadline = time.monotonic() + self.timeout_sec
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            # Take the single video from a watch+list URL; a genuine playlist still returns
            # a playlist object and is refused by `_is_playlist` below.
            "noplaylist": True,
            "ignoreconfig": True,
            "ignoreerrors": False,
            "cachedir": False,
            "simulate": True,
            "skip_download": True,
            "nocheckcertificate": False,
            "socket_timeout": 30,
            "http_headers": {"User-Agent": "mx-transcription-fetcher/0.1"},
        }
        try:
            with YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False, process=True)
                if info is None:
                    raise FetchError("unavailable", "site returned nothing")
                if _is_playlist(info):
                    raise FetchError("unsupported_url", "playlists are refused")
                if info.get("is_live"):
                    raise FetchError("live_stream", "live media is refused")
                duration = info.get("duration")
                if duration is not None and float(duration) > max_duration_seconds:
                    raise FetchError("too_long", f"duration {duration}s exceeds the limit")
                fmt = _select_format(info)
                ext = str(fmt.get("ext") or "mp4")
                head = MediaHead(
                    filename=_safe_filename(str(info.get("title") or ""), ext),
                    content_type=_EXT_MIME.get(
                        f".{_EXT_REMAP.get(ext.lower(), ext.lower())}", "application/octet-stream"
                    ),
                    duration_seconds=float(duration) if duration else None,
                )
                request = sanitized_Request(fmt["url"], headers=fmt.get("http_headers") or {})
                try:
                    response = ydl.urlopen(request)
                except Exception as exc:  # the media host may differ from the page host
                    if isinstance(exc, RefusedAddressError):
                        raise FetchError("refused_address", str(exc)) from exc
                    raise _classify(exc) from exc
                return head, self._stream(response, max_bytes, deadline)
        except FetchError:
            raise
        except DownloadError as exc:
            msg = str(exc).lower()
            if any(hint in msg for hint in _UNAVAILABLE_HINTS):
                raise FetchError("unavailable", msg[:300]) from exc
            raise _classify(exc) from exc

    @staticmethod
    def _stream(response: Any, max_bytes: int, deadline: float) -> Iterator[bytes]:
        seen = 0
        try:
            while True:
                if time.monotonic() > deadline:
                    raise FetchError("timeout", "wall-time cap exceeded")
                chunk = response.read(_CHUNK)
                if not chunk:
                    return
                seen += len(chunk)
                if seen > max_bytes:
                    raise FetchError("too_large", "media exceeds the byte limit")
                yield chunk
        finally:
            response.close()
