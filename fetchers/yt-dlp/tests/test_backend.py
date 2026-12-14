"""Format selection over the shapes yt-dlp actually produces.

Real hosts disagree about direct files: a Wikimedia `.ogg` arrives as one format with
`video_ext: "ogg"` and no codec fields at all, while some versions put a direct file
only on the info dict. Multi-format pools keep their codec fields and stay strict.
"""

from __future__ import annotations

from typing import Any

import pytest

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
