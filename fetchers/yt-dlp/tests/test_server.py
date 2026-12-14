"""Fetcher HTTP contract tests: auth, headers, streaming, caps, every error code."""

from __future__ import annotations

import io
import threading
import wave
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mx_fetcher_yt_dlp.backend import FetchError, MediaHead, YtDlpBackend
from mx_fetcher_yt_dlp.server import create_app

KEY = "test-fetch-key"


class FakeBackend:
    def __init__(self) -> None:
        self.head = MediaHead("song.mp3", "audio/mpeg", 12.5)
        self.chunks = [b"chunk-a", b"chunk-b"]
        self.error: FetchError | None = None
        self.calls: list[dict[str, Any]] = []

    def open(self, url: str, *, max_bytes: int, max_duration_seconds: float) -> Any:
        self.calls.append(
            {"url": url, "max_bytes": max_bytes, "max_duration": max_duration_seconds}
        )
        if self.error:
            raise self.error
        return self.head, iter(self.chunks)


def client_for(backend: Any, api_key: str | None = KEY) -> TestClient:
    @asynccontextmanager
    async def open_fetch(request):
        head, stream = backend.open(**request)

        async def chunks():
            for chunk in stream:
                yield chunk

        yield head, chunks()

    return TestClient(create_app(open_fetch, api_key=api_key))


def body(url: str = "https://example.com/x", **kw: Any) -> dict[str, Any]:
    return {"url": url, "max_bytes": 1000, "max_duration_seconds": 60.0, **kw}


def test_health_is_unauthenticated() -> None:
    response = client_for(FakeBackend()).get("/health")
    response.raise_for_status()
    assert response.json() == {"status": "ok", "service": "yt-dlp-fetcher"}


def test_auth_required() -> None:
    backend = FakeBackend()
    client = client_for(backend)
    assert client.post("/v1/fetch", json=body()).status_code == 401
    assert (
        client.post("/v1/fetch", json=body(), headers={"Authorization": "***"}).status_code == 401
    )
    assert backend.calls == []


def test_success_streams_with_headers() -> None:
    backend = FakeBackend()
    response = client_for(backend).post(
        "/v1/fetch",
        json=body("https://example.com/song"),
        headers={"Authorization": f"Bearer {KEY}"},
    )
    response.raise_for_status()
    assert response.content == b"chunk-achunk-b"
    assert response.headers["x-filename"] == "song.mp3"
    assert response.headers["x-content-type"] == "audio/mpeg"
    assert response.headers["x-duration-seconds"] == "12.5"
    assert backend.calls == [
        {"url": "https://example.com/song", "max_bytes": 1000, "max_duration": 60.0}
    ]


def test_duration_header_omitted_when_unknown() -> None:
    backend = FakeBackend()
    backend.head = MediaHead("x.mp3", "audio/mpeg", None)
    response = client_for(backend).post(
        "/v1/fetch", json=body(), headers={"Authorization": f"Bearer {KEY}"}
    )
    assert "x-duration-seconds" not in response.headers


@pytest.mark.parametrize(
    ("code", "http"),
    [
        ("unsupported_url", 415),
        ("unavailable", 404),
        ("refused_address", 403),
        ("too_large", 413),
        ("too_long", 413),
        ("live_stream", 415),
        ("timeout", 504),
    ],
)
def test_error_codes(code: str, http: int) -> None:
    backend = FakeBackend()
    backend.error = FetchError(code, "detail")
    response = client_for(backend).post(
        "/v1/fetch", json=body(), headers={"Authorization": f"Bearer {KEY}"}
    )
    assert response.status_code == http
    assert response.json()["code"] == code


@pytest.mark.parametrize(
    "bad",
    [
        {},  # no url
        {"url": "", "max_bytes": 10, "max_duration_seconds": 10},
        {"url": "https://x", "max_bytes": 0, "max_duration_seconds": 10},
        {"url": "https://x", "max_bytes": 10},  # no duration cap
    ],
)
def test_request_validation(bad: dict[str, Any]) -> None:
    response = client_for(FakeBackend()).post(
        "/v1/fetch", json=bad, headers={"Authorization": f"Bearer {KEY}"}
    )
    assert response.status_code == 415


# --- real backend against a real local server (guard on, then off) ------------


def _make_wav() -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x00\x00" * 800)
    return buffer.getvalue()


WAV = _make_wav()


class _MediaHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/temporary.wav":
            self.send_error(503)
            return
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Content-Length", str(len(WAV)))
        self.end_headers()
        self.wfile.write(WAV)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture()
def media_server() -> Any:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _MediaHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/clip.wav"
    server.shutdown()
    server.server_close()


def test_backend_refuses_loopback_with_guard_active(media_server: str) -> None:
    backend = YtDlpBackend(timeout_sec=30)
    with pytest.raises(FetchError) as excinfo:
        backend.open(media_server, max_bytes=10_000_000, max_duration_seconds=600)
    assert excinfo.value.code == "refused_address"


def test_backend_allows_private_when_flagged(
    media_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("mx_fetcher_yt_dlp.backend.check_host", lambda host: None)
    backend = YtDlpBackend(timeout_sec=30)
    head, stream = backend.open(media_server, max_bytes=10_000_000, max_duration_seconds=600)
    data = b"".join(stream)
    assert data == WAV
    assert head.filename.endswith(".wav")
    assert head.content_type == "audio/wav"


def test_backend_too_large_caps_the_stream(
    media_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("mx_fetcher_yt_dlp.backend.check_host", lambda host: None)
    backend = YtDlpBackend(timeout_sec=30)
    _, stream = backend.open(media_server, max_bytes=10, max_duration_seconds=600)
    with pytest.raises(FetchError) as excinfo:
        b"".join(stream)
    assert excinfo.value.code == "too_large"


def test_scheme_is_refused_before_any_network() -> None:
    backend = YtDlpBackend(timeout_sec=30)
    with pytest.raises(FetchError) as excinfo:
        backend.open("file:///etc/passwd", max_bytes=100, max_duration_seconds=60)
    assert excinfo.value.code == "refused_address"


def test_empty_key_disables_fetch() -> None:
    backend = FakeBackend()
    client = client_for(backend, api_key=None)
    assert client.get("/health").status_code == 200
    assert client.post("/v1/fetch", json=body()).status_code == 503
    assert backend.calls == []


def test_subprocess_fetch_streams_media(media_server: str) -> None:
    from mx_fetcher_yt_dlp.process import fetch_process

    app = create_app(lambda request: fetch_process(request, 5, True), api_key=KEY)
    response = TestClient(app).post(
        "/v1/fetch",
        json=body(media_server, max_bytes=10000),
        headers={"Authorization": f"Bearer {KEY}"},
    )
    assert response.status_code == 200
    assert response.content == WAV


def test_subprocess_maps_origin_503_to_retryable_response(media_server: str) -> None:
    from mx_fetcher_yt_dlp.process import fetch_process

    app = create_app(lambda request: fetch_process(request, 5, True), api_key=KEY)
    response = TestClient(app).post(
        "/v1/fetch",
        json=body(media_server.replace("/clip.wav", "/temporary.wav")),
        headers={"Authorization": f"Bearer {KEY}"},
    )
    assert response.status_code == 504
    assert response.json()["code"] == "timeout"


def test_subprocess_deadline_covers_extraction() -> None:
    from mx_fetcher_yt_dlp.process import fetch_process

    requested = threading.Event()
    release = threading.Event()

    class StalledOrigin(_MediaHandler):
        def do_GET(self) -> None:
            requested.set()
            release.wait(5)

    server = ThreadingHTTPServer(("127.0.0.1", 0), StalledOrigin)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        app = create_app(lambda request: fetch_process(request, 1, True), api_key=KEY)
        response = TestClient(app).post(
            "/v1/fetch",
            json=body(f"http://127.0.0.1:{server.server_port}/clip.wav"),
            headers={"Authorization": f"Bearer {KEY}"},
        )
        assert requested.is_set()
        assert response.status_code == 504
        assert response.json()["code"] == "timeout"
    finally:
        release.set()
        server.shutdown()
        server.server_close()


def test_unicode_title_has_an_ascii_header() -> None:
    from mx_fetcher_yt_dlp.backend import _safe_filename

    backend = FakeBackend()
    backend.head = MediaHead(_safe_filename("東京", "m4a"), "audio/mp4", None)
    response = client_for(backend).post(
        "/v1/fetch", json=body(), headers={"Authorization": f"Bearer {KEY}"}
    )
    assert response.status_code == 200
    assert response.headers["x-filename"] == "media.m4a"
