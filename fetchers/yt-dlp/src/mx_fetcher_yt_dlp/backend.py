"""yt-dlp wrapper: one URL in, one capped media stream out.

Import boundaries on purpose: `yt_dlp` is imported at module level (this whole project
is the yt-dlp boundary), and nothing here knows about Temporal, PostgreSQL, job records,
MCP or mx-knowledge.
"""

from __future__ import annotations

import logging
import math
import re
import socket
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError as StdHTTPError
from urllib.parse import urlsplit

from yt_dlp import YoutubeDL  # type: ignore[import-untyped]
from yt_dlp.networking import Request  # type: ignore[import-untyped]
from yt_dlp.networking.exceptions import (  # type: ignore[import-untyped]
    CertificateVerifyError,
    HTTPError,
    RequestError,
    TransportError,
)
from yt_dlp.utils import DownloadError  # type: ignore[import-untyped]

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
# Seconds past a format's `available_at` before the first media request: the host answers
# 403 until then, and yt-dlp's own downloader also rounds the wait up (issue #7).
_AVAILABLE_AT_MARGIN = 1.0

logger = logging.getLogger(__name__)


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
    base = (
        re.sub(r"[^\w\-. ()\[\]]+", "_", title or "media", flags=re.ASCII).strip(" ._")[:120]
        or "media"
    )
    base = base.replace("..", "_")
    ext = _EXT_REMAP.get(ext.lower().lstrip("."), ext.lower().lstrip("."))
    if not ext.startswith("."):
        ext = f".{ext}"
    return f"{base}{ext[:16]}"


def _http_detail(err: BaseException, url: str | None) -> str:
    """`HTTP <status> from <host>`: the cause of an HTTP failure without the signed URL."""
    response_url = getattr(getattr(err, "response", None), "url", None)
    target = response_url or getattr(err, "url", None) or url
    host = None
    if isinstance(target, str):
        try:
            host = urlsplit(target).hostname
        except ValueError:
            host = None
    status = getattr(err, "status", None)
    return f"HTTP {status} from {host}" if host else f"HTTP {status}"


class _YtDlpLogger:
    """yt-dlp's own messages, logged at DEBUG only: they can hold full URLs (R10, D8).

    With a logger set, yt-dlp prints nothing itself and still raises its errors.
    """

    _log = logging.getLogger("mx_fetcher_yt_dlp.yt_dlp")

    def debug(self, msg: str) -> None:
        self._log.debug("%s", msg)

    info = warning = error = debug


def _classify(exc: BaseException, url: str | None = None) -> FetchError:
    """Map a yt-dlp or network failure onto a stable code and a detail the fetcher writes.

    `url` names the request that failed when the exception does not carry it (the media
    host often differs from the page host). Third-party text only chooses the code: yt-dlp's
    messages can hold full URLs, a redirect target's query included (PR #8, R9).
    """
    pending = [exc]
    seen: set[int] = set()
    transient = False
    named = exc  # the last yt-dlp exception the walk visits names a fallback's cause (D7)
    while pending:
        err = pending.pop()
        if id(err) in seen:
            continue
        seen.add(id(err))
        if type(err).__module__.startswith("yt_dlp."):
            named = err
        if isinstance(err, RefusedAddressError):
            # The guard's text names the address: the server logs it and returns a fixed
            # text instead (server._error, R5).
            return FetchError("refused_address", str(err))
        if isinstance(err, (HTTPError, StdHTTPError)):
            status = err.status
            detail = _http_detail(err, url)
            if isinstance(status, int) and (status >= 500 or status in (408, 429)):
                return FetchError("timeout", detail)
            return FetchError("unavailable", detail)
        if isinstance(err, CertificateVerifyError):
            return FetchError("unavailable", "certificate verification failed")
        if isinstance(err, (TimeoutError, ConnectionError, TransportError)) or (
            isinstance(err, socket.gaierror) and err.errno == socket.EAI_AGAIN
        ):
            transient = True
        info = getattr(err, "exc_info", None)
        for cause in (
            err.__cause__,
            err.__context__,
            getattr(err, "cause", None),
            getattr(err, "reason", None),
            info[1] if info else None,
            # yt-dlp keeps a handler's non-network error (the guard's) only here, unchained.
            *getattr(err, "unexpected_errors", ()),
        ):
            if isinstance(cause, BaseException):
                pending.append(cause)
    msg = str(exc).lower()  # chooses the code only, never the detail
    # Some extractors discard the exception chain when converting errors to DownloadError.
    if transient or re.search(
        r"http error (?:5[0-9]{2}|429|408)\b|connection (?:refused|reset)|timed out"
        r"|temporary failure in name resolution",
        msg,
    ):
        return FetchError("timeout", "temporary origin failure")
    cause = type(named).__name__
    if "unsupported url" in msg or "no formats" in msg or "not supported" in msg:
        return FetchError("unsupported_url", f"the site or its media is not supported ({cause})")
    return FetchError("unavailable", f"the site or its media is unavailable ({cause})")


def _is_playlist(info: dict[str, Any]) -> bool:
    """Whether `extract_info` handed back a playlist rather than one media item.

    `noplaylist=True` already reduces a `watch?v=..&list=..` URL to its single video (the
    one-audio-per-URL case we want), so anything still shaped like a playlist here is a
    genuine playlist to refuse. Check the several forms yt-dlp uses so a version that sets
    `type` instead of `_type`, or returns a processed `entries` list, cannot slip through.
    """
    if any(info.get(k) in ("playlist", "multi_video") for k in ("_type", "type")):
        return True
    entries = info.get("entries")
    return isinstance(entries, (list, tuple)) and len(entries) > 1


def _select_format(info: dict[str, Any]) -> dict[str, Any]:
    formats = [f for f in info.get("formats") or [] if f.get("url")]
    if not formats and info.get("url"):
        # Some yt-dlp versions put a direct file only on the info dict itself.
        formats = [info]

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

    def direct(fmt: dict[str, Any]) -> bool:
        parts = urlsplit(fmt["url"])
        return (
            parts.scheme in ("http", "https")
            and bool(parts.hostname)
            and parts.username is None
            and fmt.get("protocol", parts.scheme) in ("http", "https")
            and not fmt.get("fragments")
            and not parts.path.lower().endswith((".mpd", ".m3u8"))
            and ("." + str(fmt.get("ext") or "mp4").lower() in _EXT_MIME or fmt.get("ext") == "m4s")
        )

    pool = [f for f in formats if direct(f) and has_audio(f)]
    candidates = [f for f in pool if audio_only(f)] or pool

    def rate(fmt: dict[str, Any]) -> float:
        return float(fmt.get("tbr") or fmt.get("abr") or fmt.get("vbr") or 0.0)

    if not candidates:
        raise FetchError("unsupported_url", "no downloadable media with audio")
    return max(candidates, key=rate)


class SingleMediaDL(YoutubeDL):  # type: ignore[misc]
    def process_ie_result(
        self,
        ie_result: dict[str, Any],
        download: bool = True,
        extra_info: dict[str, Any] | None = None,
    ) -> Any:
        if _is_playlist(ie_result):
            raise FetchError("unsupported_url", "playlists are refused")
        return super().process_ie_result(ie_result, download, extra_info)


class YtDlpBackend:
    """Streams the best audio-only representation of one URL, with hard caps."""

    def __init__(self, timeout_sec: float = 1800.0, *, allow_private: bool = False) -> None:
        self.timeout_sec = timeout_sec
        self.allow_private = allow_private

    def open(
        self, url: str, *, max_bytes: int, max_duration_seconds: float
    ) -> tuple[MediaHead, Iterator[bytes]]:
        try:
            parts = urlsplit(url)
            if (
                parts.scheme not in ("http", "https")
                or not parts.hostname
                or parts.username is not None
            ):
                raise FetchError("refused_address", "expected an HTTP(S) URL without credentials")
            _ = parts.port
            if not self.allow_private:
                check_host(parts.hostname)
        except (ValueError, RefusedAddressError) as exc:
            raise FetchError("refused_address", "invalid or refused host") from exc
        except TimeoutError as exc:
            raise _classify(exc) from exc

        deadline = time.monotonic() + self.timeout_sec
        opts: dict[str, Any] = {
            "quiet": True,
            "logtostderr": True,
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
            "proxy": "",
            "socket_timeout": 30,
            "http_headers": {"User-Agent": "mx-transcription-fetcher/0.1"},
            "logger": _YtDlpLogger(),
        }
        # yt-dlp stays open until the stream ends: ranged reads make further requests.
        ydl = SingleMediaDL(opts)
        try:
            info = ydl.extract_info(url, download=False, process=True)
            if info is None:
                raise FetchError("unavailable", "site returned nothing")
            if _is_playlist(info):
                raise FetchError("unsupported_url", "playlists are refused")
            if info.get("is_live"):
                raise FetchError("live_stream", "live media is refused")
            duration = info.get("duration")
            if duration is not None and float(duration) > max_duration_seconds:
                raise FetchError(
                    "too_long",
                    f"duration {_seconds(float(duration))}s exceeds the limit",
                )
            fmt = _select_format(info)
            ext = str(fmt.get("ext") or "mp4")
            head = MediaHead(
                filename=_safe_filename(str(info.get("title") or ""), ext),
                content_type=_EXT_MIME.get(
                    f".{_EXT_REMAP.get(ext.lower(), ext.lower())}", "application/octet-stream"
                ),
                duration_seconds=float(duration) if duration else None,
            )
            piece = _piece_size(fmt)
            headers = dict(fmt.get("http_headers") or {})
            _wait_until_available(fmt, deadline)
            response = _request(ydl, fmt["url"], headers, (0, piece - 1) if piece else None)
        except BaseException as exc:
            ydl.close()
            # A request error escapes extraction unwrapped (e.g. a refused redirect), so it
            # is classified too rather than crashing the fetch (R8).
            if isinstance(exc, (DownloadError, RequestError, RefusedAddressError)):
                raise _classify(exc) from exc
            raise
        chunks = _media_chunks(ydl, fmt["url"], headers, piece, response)
        return head, self._stream(chunks, max_bytes, deadline, ydl)

    @staticmethod
    def _stream(
        chunks: Iterator[bytes], max_bytes: int, deadline: float, ydl: Any
    ) -> Iterator[bytes]:
        seen = 0
        try:
            for chunk in chunks:
                if time.monotonic() > deadline:
                    raise FetchError("timeout", "wall-time cap exceeded")
                seen += len(chunk)
                if seen > max_bytes:
                    raise FetchError("too_large", "media exceeds the byte limit")
                yield chunk
        finally:
            close = getattr(chunks, "close", None)
            if close is not None:
                close()
            ydl.close()


def _wait_until_available(fmt: dict[str, Any], deadline: float) -> None:
    """Sleep until the format's `available_at` (a Unix time) plus the margin, if still ahead.

    YouTube hands out media URLs that answer 403 until a few seconds after extraction;
    yt-dlp's own downloader waits for them the same way (issue #7). A wait that would end
    past the fetch deadline fails now as `timeout` instead of sleeping into it.
    """
    available_at = fmt.get("available_at")
    if (
        not isinstance(available_at, (int, float))
        or isinstance(available_at, bool)
        or not math.isfinite(available_at)
    ):
        return
    wait = available_at + _AVAILABLE_AT_MARGIN - time.time()
    if wait <= 0:
        return
    if time.monotonic() + wait > deadline:
        raise FetchError("timeout", f"media becomes available in {wait:.1f}s, past the deadline")
    logger.info("waiting %.1fs for the media to become available", wait)
    time.sleep(wait)


def _piece_size(fmt: dict[str, Any]) -> int | None:
    """The piece size yt-dlp attaches to a format whose host throttles long reads.

    YouTube serves one unranged request at about playback speed, but ranged requests of
    this size at full speed; yt-dlp's own downloader reads in these pieces too (issue #5).
    """
    size = (fmt.get("downloader_options") or {}).get("http_chunk_size")
    return size if isinstance(size, int) and size > 0 else None


def _request(
    ydl: Any, url: str, headers: dict[str, str], byte_range: tuple[int, int] | None
) -> Any:
    if byte_range is not None:
        headers = {**headers, "Range": f"bytes={byte_range[0]}-{byte_range[1]}"}
    try:
        return ydl.urlopen(Request(url, headers=headers))
    except Exception as exc:  # the media host may differ from the page host
        raise _classify(exc, url) from exc


def _seconds(value: float) -> str:
    """A duration to one decimal, rounded up so it never reads as within a limit it exceeds."""
    if not math.isfinite(value):
        return str(value)
    return f"{math.ceil(value * 10) / 10:.1f}".removesuffix(".0")


def _read(response: Any, url: str) -> bytes:
    """One chunk of the body; a dropped or stalled read fails with a code like a request (R11)."""
    try:
        data: bytes = response.read(_CHUNK)
    except Exception as exc:
        raise _classify(exc, url) from exc
    return data


def _total_size(content_range: str | None) -> int | None:
    match = re.fullmatch(r"\s*bytes\s+\d+-\d+/(\d+)\s*", content_range or "")
    return int(match.group(1)) if match else None


def _media_chunks(
    ydl: Any, url: str, headers: dict[str, str], piece: int | None, response: Any
) -> Iterator[bytes]:
    """The media's bytes: one response, or consecutive ranges of `piece` bytes.

    A host that ignores the range answers 200 with the whole file, which is read as is.
    """
    start = 0
    total: int | None = None
    while True:
        ranged = piece is not None and response.status == 206
        if ranged and total is None:
            total = _total_size(response.headers.get("Content-Range"))
        got = 0
        try:
            while chunk := _read(response, url):
                got += len(chunk)
                yield chunk
        finally:
            response.close()
        if not ranged:
            return
        assert piece is not None
        start += got
        if total is not None and start >= total:
            return
        if total is None and got < piece:
            return
        if got == 0:
            raise FetchError("timeout", "the media host returned an empty range")
        response = _request(ydl, url, headers, (start, start + piece - 1))
