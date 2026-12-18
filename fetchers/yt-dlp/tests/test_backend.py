"""Format selection over the shapes yt-dlp actually produces.

Real hosts disagree about direct files: a Wikimedia `.ogg` arrives as one format with
`video_ext: "ogg"` and no codec fields at all, while some versions put a direct file
only on the info dict. Multi-format pools keep their codec fields and stay strict.
"""

from __future__ import annotations

import io
import math
from typing import Any

import pytest
from yt_dlp.networking import Response  # type: ignore[import-untyped]
from yt_dlp.networking.exceptions import HTTPError  # type: ignore[import-untyped]

from mx_fetcher_yt_dlp.backend import FetchError, YtDlpBackend, _is_playlist, _select_format

URL = "https://upload.example.org/clip"


def test_direct_file_with_sparse_codec_fields_is_selected() -> None:
    # The Wikimedia `.ogg` shape that was refused as `unsupported_url`.
    info = {
        "url": URL,
        "formats": [{"url": URL, "ext": "ogg", "video_ext": "ogg", "audio_ext": "none"}],
    }
    assert _select_format(info)["url"] == URL


def test_direct_file_without_formats_falls_back_to_the_info_url() -> None:
    assert _select_format({"url": URL, "ext": "wav"})["url"] == URL


def test_audio_only_beats_a_combined_format() -> None:
    info = {
        "formats": [
            {"url": f"{URL}/v", "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a", "tbr": 900},
            {"url": f"{URL}/a", "ext": "m4a", "vcodec": "none", "acodec": "mp4a", "tbr": 128},
        ]
    }
    assert _select_format(info)["url"] == f"{URL}/a"


def test_video_only_pool_is_still_refused() -> None:
    info = {
        "formats": [
            {"url": f"{URL}/a", "ext": "mp4", "vcodec": "avc1", "acodec": "none", "tbr": 500},
            {"url": f"{URL}/b", "ext": "mp4", "vcodec": "avc1", "acodec": "none", "tbr": 200},
        ]
    }
    with pytest.raises(FetchError, match="no downloadable media with audio"):
        _select_format(info)


# -- Playlist refusal (issue #3, M9) ------------------------------------------------------


def test_is_playlist_covers_every_form_yt_dlp_emits() -> None:
    assert _is_playlist({"_type": "playlist", "entries": [1, 2]})
    assert _is_playlist({"type": "playlist", "entries": [1, 2]})
    assert _is_playlist({"entries": [{"url": f"{URL}/a"}, {"url": f"{URL}/b"}]})


def test_is_not_a_single_video_or_a_reduced_watch_list() -> None:
    # A plain video, and the single item a watch+list URL is reduced to, are never a playlist.
    assert not _is_playlist({"url": URL, "title": "clip", "ext": "m4a"})
    assert not _is_playlist({"url": URL, "entries": [{"url": URL}]})  # single, not a list


class _FakeYdl:
    """Stands in for `YoutubeDL` so the playlist branch runs without a network."""

    def __init__(self, opts: dict[str, Any]) -> None:
        self.opts = opts

    def __enter__(self) -> _FakeYdl:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def close(self) -> None:
        pass

    def extract_info(self, url: str, download: bool, process: bool) -> dict[str, Any]:
        return {"_type": "playlist", "entries": [{"title": "one"}, {"title": "two"}]}


def test_open_refuses_a_playlist_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("mx_fetcher_yt_dlp.backend.check_host", lambda host: None)
    monkeypatch.setattr("mx_fetcher_yt_dlp.backend.SingleMediaDL", _FakeYdl)
    backend = YtDlpBackend(timeout_sec=30)
    with pytest.raises(FetchError) as excinfo:
        backend.open(
            "https://example.com/playlist?list=abc",
            max_bytes=10_000_000,
            max_duration_seconds=600,
        )
    assert excinfo.value.code == "unsupported_url"


def test_segmented_format_cannot_outrank_direct_media() -> None:
    manifest = {"url": f"{URL}/index.m3u8", "ext": "mp4", "protocol": "m3u8_native", "tbr": 500}
    direct = {"url": f"{URL}/audio.m4a", "ext": "m4a", "tbr": 100}
    assert _select_format({"formats": [manifest, direct]}) == direct
    with pytest.raises(FetchError) as excinfo:
        _select_format({"formats": [manifest]})
    assert excinfo.value.code == "unsupported_url"


@pytest.mark.parametrize(
    "failure",
    [
        "HTTP Error 503: Service Unavailable",
        "connection refused",
        "connection reset by peer",
        "temporary failure in name resolution",
        "The read operation timed out",
    ],
)
def test_classifies_transient_download_errors(failure: str) -> None:
    from yt_dlp.utils import DownloadError

    from mx_fetcher_yt_dlp.backend import _classify

    assert _classify(DownloadError(failure)).code == "timeout"
    assert _classify(DownloadError("This video is private")).code == "unavailable"


def test_rejects_playlist_before_yt_dlp_processes_entries() -> None:
    from mx_fetcher_yt_dlp.backend import SingleMediaDL

    def entries():
        raise AssertionError("playlist entries were advanced")
        yield

    with (
        SingleMediaDL({"quiet": True}, auto_init=False) as ydl,
        pytest.raises(FetchError) as excinfo,
    ):
        ydl.process_ie_result({"_type": "multi_video", "entries": entries()}, download=False)
    assert excinfo.value.code == "unsupported_url"


# -- Ranged reads (issue #5) ---------------------------------------------------------------

MEDIA = bytes(range(256)) * 40  # 10240 bytes
MEDIA_URL = "https://media.example.net/a.webm?sig=secret"  # its own host, as on YouTube


class _Response:
    def __init__(self, status: int, body: bytes, headers: dict[str, str]) -> None:
        self.status, self.headers, self._body, self.closed = status, headers, body, False

    def read(self, size: int) -> bytes:
        chunk, self._body = self._body[:size], self._body[size:]
        return chunk

    def close(self) -> None:
        self.closed = True


class _MediaYdl:
    """A host that answers ranges with 206 (or ignores them with 200) for one format."""

    honour_ranges = True
    piece: int | None = 4096
    last: _MediaYdl

    def __init__(self, opts: dict[str, Any]) -> None:
        self.ranges: list[str | None] = []
        self.closed = False
        _MediaYdl.last = self

    def close(self) -> None:
        self.closed = True

    def extract_info(self, url: str, download: bool, process: bool) -> dict[str, Any]:
        fmt: dict[str, Any] = {"url": MEDIA_URL, "ext": "webm", "vcodec": "none",
                               "acodec": "opus", "http_headers": {"X-Format": "1"}}  # fmt: skip
        if self.piece is not None:
            fmt["downloader_options"] = {"http_chunk_size": self.piece}
        return {"title": "talk", "duration": 60, "formats": [fmt]}

    def urlopen(self, request: Any) -> _Response:
        assert request.headers.get("X-Format") == "1"  # the format's headers go on every piece
        byte_range = request.headers.get("Range")
        self.ranges.append(byte_range)
        if byte_range is None or not self.honour_ranges:
            return _Response(200, MEDIA, {})
        start, end = (int(n) for n in byte_range.removeprefix("bytes=").split("-"))
        body = MEDIA[start : end + 1]
        return _Response(
            206, body, {"Content-Range": f"bytes {start}-{start + len(body) - 1}/{len(MEDIA)}"}
        )


@pytest.fixture()
def media_ydl(monkeypatch: pytest.MonkeyPatch) -> type[_MediaYdl]:
    monkeypatch.setattr("mx_fetcher_yt_dlp.backend.check_host", lambda host: None)
    monkeypatch.setattr("mx_fetcher_yt_dlp.backend.SingleMediaDL", _MediaYdl)
    monkeypatch.setattr(_MediaYdl, "honour_ranges", True)
    monkeypatch.setattr(_MediaYdl, "piece", 4096)
    return _MediaYdl


def _fetch(max_bytes: int = 10_000_000, timeout_sec: float = 30) -> bytes:
    backend = YtDlpBackend(timeout_sec=timeout_sec)
    _, stream = backend.open(URL, max_bytes=max_bytes, max_duration_seconds=600)
    return b"".join(stream)


def test_a_format_with_a_piece_size_is_read_in_ranges(media_ydl: type[_MediaYdl]) -> None:
    assert _fetch() == MEDIA
    assert media_ydl.last.ranges == ["bytes=0-4095", "bytes=4096-8191", "bytes=8192-12287"]
    assert media_ydl.last.closed  # yt-dlp is closed once the stream ends


def test_a_host_that_ignores_the_range_is_read_whole(media_ydl: type[_MediaYdl]) -> None:
    media_ydl.honour_ranges = False
    assert _fetch() == MEDIA
    assert media_ydl.last.ranges == ["bytes=0-4095"]


def test_a_format_without_a_piece_size_is_one_request(media_ydl: type[_MediaYdl]) -> None:
    media_ydl.piece = None
    assert _fetch() == MEDIA
    assert media_ydl.last.ranges == [None]


def test_the_byte_cap_holds_across_ranges(media_ydl: type[_MediaYdl]) -> None:
    with pytest.raises(FetchError) as excinfo:
        _fetch(max_bytes=5000)
    assert excinfo.value.code == "too_large"
    assert media_ydl.last.closed


def test_the_deadline_holds_across_ranges(media_ydl: type[_MediaYdl]) -> None:
    with pytest.raises(FetchError) as excinfo:
        _fetch(timeout_sec=0)
    assert excinfo.value.code == "timeout"


# -- available_at and failure detail (issue #7) ---------------------------------------------


class _Clock:
    """Stands in for the `time` module: sleeping advances both clocks, instantly."""

    def __init__(self) -> None:
        self.wall = 1_000_000.0
        self.mono = 50.0
        self.slept: list[float] = []

    def time(self) -> float:
        return self.wall

    def monotonic(self) -> float:
        return self.mono

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.wall += seconds
        self.mono += seconds


@pytest.fixture()
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr("mx_fetcher_yt_dlp.backend.time", fake)
    return fake


class _LateYdl(_MediaYdl):
    """A YouTube-like format whose URL answers 403 until its `available_at`."""

    clock: _Clock
    available_in: float | None = 4.5

    def extract_info(self, url: str, download: bool, process: bool) -> dict[str, Any]:
        info = super().extract_info(url, download, process)
        self.available_at = 0.0
        self.requested_at: list[float] = []
        if self.available_in is not None:
            self.available_at = self.clock.time() + self.available_in
            info["formats"][0]["available_at"] = self.available_at
        return info

    def urlopen(self, request: Any) -> _Response:
        self.requested_at.append(self.clock.time())
        if self.clock.time() < self.available_at:
            raise HTTPError(Response(io.BytesIO(), request.url, {}, status=403))
        return super().urlopen(request)


@pytest.fixture()
def late_ydl(
    media_ydl: type[_MediaYdl], clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> type[_LateYdl]:
    monkeypatch.setattr("mx_fetcher_yt_dlp.backend.SingleMediaDL", _LateYdl)
    monkeypatch.setattr(_LateYdl, "clock", clock, raising=False)
    monkeypatch.setattr(_LateYdl, "available_in", 4.5)
    return _LateYdl


def _late(ydl: type[_LateYdl]) -> _LateYdl:
    last = ydl.last
    assert isinstance(last, _LateYdl)
    return last


def test_media_is_requested_only_once_the_format_is_available(
    late_ydl: type[_LateYdl], clock: _Clock, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("INFO", logger="mx_fetcher_yt_dlp.backend"):
        assert _fetch() == MEDIA
    assert clock.slept == [pytest.approx(5.5)]  # 4.5 s ahead, plus the 1 s margin (R1)
    assert "waiting 5.5s for the media to become available" in caplog.text  # D1
    fetch = _late(late_ydl)
    assert fetch.requested_at[0] >= fetch.available_at + 1
    assert late_ydl.last.ranges[0] == "bytes=0-4095"  # the first request was not refused


def test_a_format_that_just_became_available_still_gets_the_margin(
    late_ydl: type[_LateYdl], clock: _Clock
) -> None:
    late_ydl.available_in = -0.5
    assert _fetch() == MEDIA
    assert clock.slept == [pytest.approx(0.5)]


@pytest.mark.parametrize("available_in", [-2.0, None, math.nan])
def test_a_format_already_available_is_requested_at_once(
    late_ydl: type[_LateYdl], clock: _Clock, available_in: float | None
) -> None:
    late_ydl.available_in = available_in  # passed over 1 s ago, missing, or not a number
    assert _fetch() == MEDIA
    assert clock.slept == []


def test_a_wait_past_the_deadline_fails_as_timeout(late_ydl: type[_LateYdl], clock: _Clock) -> None:
    late_ydl.available_in = 60
    with pytest.raises(FetchError) as excinfo:
        _fetch(timeout_sec=30)
    assert excinfo.value.code == "timeout"
    assert str(excinfo.value) == "media becomes available in 61.0s, past the deadline"  # R2
    assert clock.slept == []
    assert late_ydl.last.ranges == []  # no media request was made
    assert late_ydl.last.closed


def test_a_refused_media_request_names_the_status_and_the_media_host(
    late_ydl: type[_LateYdl], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Without the wait, the media host's 403 must survive as the failure's detail.
    monkeypatch.setattr("mx_fetcher_yt_dlp.backend._wait_until_available", lambda f, d: None)
    with pytest.raises(FetchError) as excinfo:
        _fetch()
    assert excinfo.value.code == "unavailable"
    assert str(excinfo.value) == "HTTP 403 from media.example.net"  # the media host, no query


def test_an_http_error_without_a_url_names_the_requested_host() -> None:
    # The request URL `_request` passes is the fallback when the error carries none.
    from mx_fetcher_yt_dlp.backend import _request

    class RefusingYdl:
        def urlopen(self, request: Any) -> Any:
            raise HTTPError(Response(io.BytesIO(), "", {}, status=403))

    with pytest.raises(FetchError) as excinfo:
        _request(RefusingYdl(), MEDIA_URL, {}, None)
    assert str(excinfo.value) == "HTTP 403 from media.example.net"


def test_classify_keeps_the_status_of_a_transient_http_error() -> None:
    from mx_fetcher_yt_dlp.backend import _classify

    error = _classify(
        HTTPError(Response(io.BytesIO(), "https://media.example.net/a", {}, status=429))
    )
    assert error.code == "timeout"
    assert str(error) == "HTTP 429 from media.example.net"


# --- details the fetcher writes itself (R9, D7) -----------------------------------


def test_the_fallback_names_the_last_exception_the_walk_visits() -> None:
    # `report_error` wraps the extractor's error; its text (here a signed URL) stays inside.
    from yt_dlp.utils import DownloadError, ExtractorError

    from mx_fetcher_yt_dlp.backend import _classify

    inner = ExtractorError("Private video https://media.example.net/a?sig=private-secret")
    outer = DownloadError("ERROR: " + str(inner), (type(inner), inner, None))
    error = _classify(outer)
    assert error.code == "unavailable"
    assert str(error) == "the site or its media is unavailable (ExtractorError)"


def test_too_long_prints_the_parsed_duration(monkeypatch: pytest.MonkeyPatch) -> None:
    class LongYdl(_MediaYdl):
        def extract_info(self, url: str, download: bool, process: bool) -> dict[str, Any]:
            return {**super().extract_info(url, download, process), "duration": " 7200\n"}

    monkeypatch.setattr("mx_fetcher_yt_dlp.backend.check_host", lambda host: None)
    monkeypatch.setattr("mx_fetcher_yt_dlp.backend.SingleMediaDL", LongYdl)
    with pytest.raises(FetchError) as excinfo:
        YtDlpBackend(timeout_sec=30).open(URL, max_bytes=10, max_duration_seconds=600)
    assert excinfo.value.code == "too_long"
    assert str(excinfo.value) == "duration 7200s exceeds the limit"


def test_too_long_never_rounds_down_to_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    class LongYdl(_MediaYdl):
        def extract_info(self, url: str, download: bool, process: bool) -> dict[str, Any]:
            return {**super().extract_info(url, download, process), "duration": 600.04}

    monkeypatch.setattr("mx_fetcher_yt_dlp.backend.check_host", lambda host: None)
    monkeypatch.setattr("mx_fetcher_yt_dlp.backend.SingleMediaDL", LongYdl)
    with pytest.raises(FetchError) as excinfo:
        YtDlpBackend(timeout_sec=30).open(URL, max_bytes=10, max_duration_seconds=600)
    assert str(excinfo.value) == "duration 600.1s exceeds the limit"  # rounded up
