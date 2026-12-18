"""Fetcher HTTP contract tests: auth, headers, streaming, caps, every error code."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import threading
import wave
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, cast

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


def test_an_unknown_code_is_logged_as_sent(caplog: pytest.LogCaptureFixture) -> None:
    # R4: the log keeps the code the backend raised, even when the response maps it.
    backend = FakeBackend()
    backend.error = FetchError("surprise", "detail")
    with caplog.at_level("WARNING", logger="mx_fetcher_yt_dlp.server"):
        response = client_for(backend).post(
            "/v1/fetch", json=body(), headers={"Authorization": f"Bearer {KEY}"}
        )
    assert response.json()["code"] == "unavailable"
    assert "fetch failed: surprise (detail)" in caplog.text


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
REFUSED = "127.0.0.2"  # a loopback address only the `refusing_guard` fixture refuses


SUBMITTED_SECRET = "submitted-secret-456"  # lowercase: the old fallback lowercased its text
REDIRECT_SECRET = "redirect-secret-123"
SIGNED_SECRET = "signed-secret-789"
STALL_RELEASE = threading.Event()


class _MediaHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/landing"):  # a page yt-dlp's generic extractor can't use
            html = b"<html><body>no media here</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
            return
        if self.path == "/start":  # to an unsupported page, with a secret the client never sent
            self.send_response(302)
            self.send_header("Location", f"/landing?token={REDIRECT_SECRET}")
            self.end_headers()
            return
        if self.path == "/stall.wav":  # starts the body, then stalls past the deadline
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(WAV)))
            self.end_headers()
            self.wfile.write(WAV[:64])
            self.wfile.flush()
            STALL_RELEASE.wait(15)
            return
        if self.path == "/short.wav":  # promises more bytes than it sends, then hangs up
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(WAV) + 100_000))
            self.end_headers()
            self.wfile.write(WAV)
            self.close_connection = True
            return
        if self.path.startswith("/other-scheme"):  # a media host sending a signed URL elsewhere
            self.send_response(302)
            self.send_header("Location", f"ftp://media.example.net/a.webm?sig={SIGNED_SECRET}")
            self.end_headers()
            return
        if self.path == "/temporary.wav":
            self.send_error(503)
            return
        if self.path == "/forbidden.wav":
            self.send_error(403)
            return
        if self.path == "/page.html":  # media on the second loopback address
            port = cast(ThreadingHTTPServer, self.server).server_port
            page = (
                f'<html><body><audio src="http://{REFUSED}:{port}/clip.wav"></audio></body></html>'
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page.encode())
            return
        if self.path == "/redirect":  # to the second loopback address, which the guard refuses
            port = cast(ThreadingHTTPServer, self.server).server_port
            self.send_response(302)
            self.send_header("Location", f"http://{REFUSED}:{port}/clip.wav")
            self.end_headers()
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


@pytest.fixture()
def refusing_guard(installed_guard: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """The real connect-time guard, refusing only `REFUSED` (looked up at each check)."""
    from mx_fetcher_yt_dlp import guard

    monkeypatch.setattr(guard, "is_refused", lambda addr: addr == REFUSED)


def test_a_refused_redirect_during_extraction_is_refused_address(
    media_server: str, refusing_guard: None
) -> None:
    # Issue #7 / R8: yt-dlp hid the guard's error, and this crashed the fetch subprocess.
    backend = YtDlpBackend(timeout_sec=30)
    with pytest.raises(FetchError) as excinfo:
        backend.open(
            media_server.replace("/clip.wav", "/redirect"),
            max_bytes=10_000_000,
            max_duration_seconds=600,
        )
    assert excinfo.value.code == "refused_address"
    assert REFUSED in str(excinfo.value)  # kept for the fetcher's log; R5 hides it


def test_a_refused_media_host_is_refused_address(media_server: str, refusing_guard: None) -> None:
    # The media request path, through `open`: before R8 this came back as `unsupported_url`.
    backend = YtDlpBackend(timeout_sec=30)
    with pytest.raises(FetchError) as excinfo:
        backend.open(
            media_server.replace("/clip.wav", "/page.html"),
            max_bytes=10_000_000,
            max_duration_seconds=600,
        )
    assert excinfo.value.code == "refused_address"
    assert REFUSED in str(excinfo.value)


def test_a_refused_address_never_leaves_the_fetcher(
    media_server: str, refusing_guard: None, caplog: pytest.LogCaptureFixture
) -> None:
    # R5: the response carries the fixed text; only the fetcher's log names the address.
    from mx_fetcher_yt_dlp.server import REFUSED_DETAIL

    with caplog.at_level("WARNING", logger="mx_fetcher_yt_dlp.server"):
        response = client_for(YtDlpBackend(timeout_sec=30)).post(
            "/v1/fetch",
            json=body(media_server.replace("/clip.wav", "/redirect")),
            headers={"Authorization": f"Bearer {KEY}"},
        )
    assert response.status_code == 403
    assert response.json() == {"code": "refused_address", "detail": REFUSED_DETAIL}
    assert REFUSED not in response.text
    assert "fetch failed: refused_address" in caplog.text and REFUSED in caplog.text


# --- third-party text stays inside the fetcher (R9, R10, R11) --------------------


def _open(url: str) -> FetchError:
    with pytest.raises(FetchError) as excinfo:
        YtDlpBackend(timeout_sec=30, allow_private=True).open(
            url, max_bytes=10_000_000, max_duration_seconds=600
        )
    return excinfo.value


def test_an_unsupported_page_keeps_the_submitted_query_out_of_the_detail(
    media_server: str,
) -> None:
    # PR #8, P1: yt-dlp's `UnsupportedError` names the whole URL, query included.
    error = _open(media_server.replace("/clip.wav", f"/landing?sig={SUBMITTED_SECRET}"))
    assert error.code == "unsupported_url"
    assert str(error) == "the site or its media is not supported (UnsupportedError)"


def test_a_redirect_to_an_unsupported_page_keeps_its_query_out_of_the_detail(
    media_server: str,
) -> None:
    # The generic extractor follows the redirect and gives up on the target's full URL.
    error = _open(media_server.replace("/clip.wav", "/start"))
    assert error.code == "unsupported_url"
    assert REDIRECT_SECRET not in str(error)


def test_a_media_request_error_keeps_the_signed_url_out_of_the_detail(media_server: str) -> None:
    # A real yt-dlp `RequestError`: requests refuses the ftp:// target, naming it in full.
    from yt_dlp import YoutubeDL  # type: ignore[import-untyped]

    from mx_fetcher_yt_dlp.backend import _request

    with YoutubeDL({"quiet": True}) as ydl, pytest.raises(FetchError) as excinfo:
        _request(ydl, media_server.replace("/clip.wav", "/other-scheme"), {}, None)
    assert excinfo.value.code == "unavailable"
    assert str(excinfo.value) == "the site or its media is unavailable (RequestError)"


def test_the_fetch_subprocess_keeps_third_party_text_inside(
    media_server: str,
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # R9 and R10 across the boundary: the response, the WARNING line and the subprocess's
    # stderr (yt-dlp printed its own "ERROR: Unsupported URL: <url>" there).
    from mx_fetcher_yt_dlp.process import fetch_process

    monkeypatch.setenv("LOG_LEVEL", "INFO")
    app = create_app(lambda request: fetch_process(request, 10, True), api_key=KEY)
    with caplog.at_level("WARNING", logger="mx_fetcher_yt_dlp.server"):
        response = TestClient(app).post(
            "/v1/fetch",
            json=body(media_server.replace("/clip.wav", "/start")),
            headers={"Authorization": f"Bearer {KEY}"},
        )
    stderr = capfd.readouterr().err
    assert response.status_code == 415
    assert response.json() == {
        "code": "unsupported_url",
        "detail": "the site or its media is not supported (UnsupportedError)",
    }
    assert "fetch failed: unsupported_url" in caplog.text
    assert REDIRECT_SECRET not in caplog.text
    assert REDIRECT_SECRET not in stderr


def test_debug_shows_yt_dlps_own_messages(
    media_server: str, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # R10: an operator chasing a non-HTTP failure turns on DEBUG and sees yt-dlp's reason.
    from mx_fetcher_yt_dlp.process import fetch_process

    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    app = create_app(lambda request: fetch_process(request, 10, True), api_key=KEY)
    response = TestClient(app).post(
        "/v1/fetch",
        json=body(media_server.replace("/clip.wav", "/start")),
        headers={"Authorization": f"Bearer {KEY}"},
    )
    assert response.json()["code"] == "unsupported_url"
    assert f"Unsupported URL: {media_server.replace('/clip.wav', '/landing')}" in (
        capfd.readouterr().err
    )


def test_a_failure_after_streaming_starts_logs_without_a_traceback(media_server: str) -> None:
    # R11: a later piece that fails printed a chained traceback with yt-dlp's text in it.
    later_piece = media_server.replace("/clip.wav", "/other-scheme")
    script = f"""
import json, sys
from yt_dlp import YoutubeDL
from mx_fetcher_yt_dlp import process
from mx_fetcher_yt_dlp.backend import MediaHead, _request

class Backend:
    def __init__(self, *args, **kwargs):
        pass

    def open(self, **request):
        def chunks():
            yield b"first piece"
            _request(YoutubeDL({{"quiet": True}}), {later_piece!r}, {{}}, (11, 20))
        return MediaHead("clip.webm", "audio/webm", None), chunks()

process.YtDlpBackend = Backend
process._run()
"""
    request = {"url": media_server, "max_bytes": 100, "max_duration_seconds": 60.0}
    result = subprocess.run(
        [sys.executable, "-c", script],
        input=json.dumps({**request, "allow_private": True, "timeout_sec": 10}),
        capture_output=True,
        text=True,
        env={**os.environ, "LOG_LEVEL": "INFO"},
    )
    assert result.returncode == 1  # the parent still sees the stream stop short
    assert result.stdout.endswith("first piece")
    assert "Traceback" not in result.stderr
    assert SIGNED_SECRET not in result.stderr
    assert (
        "WARNING:mx_fetcher_yt_dlp.process:fetch failed after streaming started: unavailable "
        "(the site or its media is unavailable (RequestError))"
    ) in result.stderr


def test_a_body_cut_short_while_streaming_is_logged_without_a_traceback(
    media_server: str, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # R11 through the real `python -m` subprocess: reading the body fails, not a request.
    from mx_fetcher_yt_dlp.process import fetch_process

    monkeypatch.setenv("LOG_LEVEL", "INFO")
    app = create_app(lambda request: fetch_process(request, 10, True), api_key=KEY)
    with pytest.raises(RuntimeError, match="stopped before completing the stream"):
        TestClient(app).post(
            "/v1/fetch",
            json=body(media_server.replace("/clip.wav", "/short.wav"), max_bytes=1_000_000),
            headers={"Authorization": f"Bearer {KEY}"},
        )
    stderr = capfd.readouterr().err
    assert "Traceback" not in stderr
    assert (
        "WARNING:mx_fetcher_yt_dlp.process:fetch failed after streaming started: timeout "
        "(temporary origin failure)"
    ) in stderr


def test_a_deadline_after_streaming_starts_is_logged_as_timeout(
    media_server: str, caplog: pytest.LogCaptureFixture
) -> None:
    # R11: the parent's timer always fires before the child's own check, so the parent logs.
    from mx_fetcher_yt_dlp.process import fetch_process

    STALL_RELEASE.clear()
    app = create_app(lambda request: fetch_process(request, 5, True), api_key=KEY)
    try:
        with (
            caplog.at_level("WARNING", logger="mx_fetcher_yt_dlp.process"),
            pytest.raises(RuntimeError, match="stopped before completing the stream"),
        ):
            TestClient(app).post(
                "/v1/fetch",
                json=body(media_server.replace("/clip.wav", "/stall.wav"), max_bytes=1_000_000),
                headers={"Authorization": f"Bearer {KEY}"},
            )
    finally:
        STALL_RELEASE.set()
    assert "fetch failed after streaming started: timeout (fetch deadline exceeded)" in caplog.text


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


def test_subprocess_keeps_the_cause_of_a_refusal(
    media_server: str, caplog: pytest.LogCaptureFixture
) -> None:
    # Issue #7: a 403 reached the job and the logs as a bare "unavailable".
    from mx_fetcher_yt_dlp.process import fetch_process

    app = create_app(lambda request: fetch_process(request, 5, True), api_key=KEY)
    with caplog.at_level("WARNING", logger="mx_fetcher_yt_dlp.server"):
        response = TestClient(app).post(
            "/v1/fetch",
            json=body(media_server.replace("/clip.wav", "/forbidden.wav")),
            headers={"Authorization": f"Bearer {KEY}"},
        )
    assert response.status_code == 404
    assert response.json() == {"code": "unavailable", "detail": "HTTP 403 from 127.0.0.1"}
    assert "fetch failed: unavailable (HTTP 403 from 127.0.0.1)" in caplog.text


def test_subprocess_logs_only_the_package_to_stderr() -> None:
    # The fetch subprocess's wait line must reach the container log (issue #7), on stderr
    # because stdout carries the media, and urllib3 must stay quiet even at DEBUG.
    script = (
        "import logging\n"
        "from mx_fetcher_yt_dlp.process import _configure_logging\n"
        "_configure_logging()\n"
        "logging.getLogger('mx_fetcher_yt_dlp.backend').info('waiting 5.5s')\n"
        "logging.getLogger('urllib3.connectionpool').debug('GET /videoplayback?sig=secret')\n"
        # urllib3 logs this WARNING with the full URL; its own NullHandler keeps Python's
        # last-resort handler from printing it (impl review J3). This guards that.
        "logging.getLogger('urllib3.connection').warning('Failed to parse headers "
        "(url=https://media.example.net/a?sig=warned-secret)')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "LOG_LEVEL": "DEBUG"},
    )
    assert result.stdout == ""
    assert "INFO:mx_fetcher_yt_dlp.backend:waiting 5.5s" in result.stderr
    assert "sig=secret" not in result.stderr
    assert "warned-secret" not in result.stderr


def test_the_fetch_subprocess_sets_up_logging_first(monkeypatch: pytest.MonkeyPatch) -> None:
    # `_run` is the subprocess's entry point; without the call the wait line is lost (D1).
    from mx_fetcher_yt_dlp import process

    calls: list[str] = []

    class Failing:
        def __init__(self, *args: object, **kwargs: object) -> None:
            calls.append("backend")

        def open(self, **request: object) -> Any:
            raise FetchError("unavailable", "nope")

    monkeypatch.setattr(process, "_configure_logging", lambda: calls.append("logging"))
    monkeypatch.setattr(process, "install_guard", lambda **kwargs: None)
    monkeypatch.setattr(process, "YtDlpBackend", Failing)
    request = {"url": "https://example.com/x", "max_bytes": 1, "max_duration_seconds": 1.0}
    monkeypatch.setattr(
        sys, "stdin", io.StringIO(json.dumps({**request, "allow_private": True, "timeout_sec": 5}))
    )
    process._run()
    assert calls == ["logging", "backend"]


def test_the_subprocess_reads_log_level_as_the_server_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The server's logging.basicConfig sets the level with Logger.setLevel, which refuses
    # "debug" (basicConfig itself is a no-op here: pytest has given root handlers).
    import logging

    from mx_fetcher_yt_dlp.process import _configure_logging

    package = logging.getLogger("mx_fetcher_yt_dlp")
    monkeypatch.setattr(package, "handlers", [])
    monkeypatch.setattr(package, "propagate", True)
    monkeypatch.setattr(package, "level", logging.NOTSET)
    monkeypatch.setenv("LOG_LEVEL", "debug")
    with pytest.raises(ValueError):
        logging.Logger("probe").setLevel("debug")
    with pytest.raises(ValueError):
        _configure_logging()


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
