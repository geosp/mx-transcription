"""Engine server contract tests with a stub backend (no model download, no GPU)."""

from __future__ import annotations

import io
import json
import math
import os
import struct
import subprocess
import sys
import wave
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mx_stt_faster_whisper.backend import (
    AudioInfo,
    DecodeOptions,
    ModelInfo,
    SegmentData,
    WordData,
)
from mx_stt_faster_whisper.server import create_app

KEY = "engine-secret"


def wav_bytes(seconds: float = 0.5, rate: int = 16000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        frames = b"".join(
            struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / rate)))
            for i in range(int(seconds * rate))
        )
        out.writeframes(frames)
    return buffer.getvalue()


class StubBackend:
    def __init__(self, *, fail_load: bool = False, decode_error: Exception | None = None) -> None:
        self.fail_load = fail_load
        self.decode_error = decode_error
        self.calls: list[DecodeOptions] = []

    def load(self) -> ModelInfo:
        if self.fail_load:
            raise RuntimeError("no weights")
        return ModelInfo(model="stub-small", model_version="abc1234", device="cpu")

    def supported_languages(self) -> list[str]:
        return ["en", "es"]

    def transcribe(
        self, audio_path: Path, options: DecodeOptions
    ) -> tuple[AudioInfo, Iterator[SegmentData]]:
        assert audio_path.is_file()
        self.calls.append(options)
        if self.decode_error is not None:
            raise self.decode_error
        words = options.word_timestamps

        def segments() -> Iterator[SegmentData]:
            yield SegmentData(
                0, 0.0, 1.5, " Hola mundo.",
                [WordData(" Hola", 0.0, 0.6, 0.9), WordData(" mundo.", 0.7, 1.5, 0.8)]
                if words else None,
                avg_logprob=-0.2,
            )  # fmt: skip
            yield SegmentData(1, 1.6, 3.0, " Adiós.", [WordData(" Adiós.", 1.6, 3.0, 0.95)]
                              if words else None)  # fmt: skip

        return AudioInfo(options.language or "es", 0.97, 3.0), segments()


def client(backend: StubBackend | None = None, *, api_key: str | None = KEY) -> TestClient:
    app = create_app(backend or StubBackend(), api_key=api_key, load_in_background=False)
    return TestClient(app)


def post(c: TestClient, *, headers: dict[str, str] | None = None, **fields: object) -> object:
    data: dict[str, object] = {"response_format": "verbose_json", **fields}
    return c.post(
        "/v1/audio/transcriptions",
        files={"file": ("audio.wav", wav_bytes(), "audio/wav")},
        data=data,
        headers={"Authorization": f"Bearer {KEY}"} if headers is None else headers,
    )


def test_health_reports_the_loaded_model() -> None:
    with client() as c:
        body = c.get("/health").json()
    assert body["status"] == "ok"
    assert body["model"] == "stub-small" and body["model_version"] == "abc1234"


def test_health_is_503_when_the_model_failed_to_load() -> None:
    with client(StubBackend(fail_load=True)) as c:
        response = c.get("/health")
        assert response.status_code == 503 and response.json()["status"] == "error"
        assert (
            c.get("/v1/capabilities", headers={"Authorization": f"Bearer {KEY}"}).status_code == 503
        )


def test_capabilities_come_from_the_model() -> None:
    with client() as c:
        body = c.get("/v1/capabilities", headers={"Authorization": f"Bearer {KEY}"}).json()
    caps = body["capabilities"]
    assert caps["languages"] == ["en", "es"]
    assert caps["word_timestamps"] is True and caps["speaker_diarization"] is False
    assert set(caps["options"]) == {"beam_size", "temperature", "vad_filter", "initial_prompt"}


def test_v1_routes_require_the_engine_key() -> None:
    with client() as c:
        assert c.get("/v1/capabilities").status_code == 401
        assert post(c, headers={}).status_code == 401
        assert post(c, headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_verbose_json_with_nested_and_top_level_words() -> None:
    backend = StubBackend()
    with client(backend) as c:
        response = post(c, **{"timestamp_granularities[]": ["segment", "word"], "language": "es"})
    assert response.status_code == 200
    body = response.json()
    assert body["language"] == "es" and body["duration"] == 3.0
    assert body["text"] == "Hola mundo. Adiós."
    assert body["segments"][0]["words"][1] == {
        "word": " mundo.", "start": 0.7, "end": 1.5, "probability": 0.8
    }  # fmt: skip
    assert len(body["words"]) == 3
    assert body["model"] == "stub-small" and body["model_version"] == "abc1234"
    assert backend.calls[0].word_timestamps is True and backend.calls[0].language == "es"


def test_options_map_to_decode_options() -> None:
    backend = StubBackend()
    with client(backend) as c:
        response = post(c, beam_size="3", temperature="0.2", vad_filter="true", prompt="Bible")
    assert response.status_code == 200
    opts = backend.calls[0]
    assert (opts.beam_size, opts.temperature, opts.vad_filter, opts.initial_prompt) == (
        3, 0.2, True, "Bible"
    )  # fmt: skip
    assert "words" not in response.json()


@pytest.mark.parametrize(
    "fields",
    [
        {"language": "fr"},
        {"beam_size": "99"},
        {"temperature": "hot"},
        {"response_format": "srt"},
        {"timestamp_granularities[]": "character"},
        {"unexpected": "x"},
    ],
)
def test_invalid_requests_are_422(fields: dict[str, str]) -> None:
    with client() as c:
        assert post(c, **fields).status_code == 422


def test_undecodable_audio_is_422_and_other_failures_500() -> None:
    class InvalidDataError(Exception):
        pass

    with client(StubBackend(decode_error=InvalidDataError("bad"))) as c:
        assert post(c).status_code == 422
    with client(StubBackend(decode_error=RuntimeError("boom"))) as c:
        assert post(c).status_code == 500


def parse_sse(body: str) -> list[tuple[str, dict[str, object]]]:
    events = []
    for block in body.split("\n\n"):
        lines = [line for line in block.splitlines() if not line.startswith(":")]
        if not lines:
            continue
        fields = dict(line.split(": ", 1) for line in lines)
        events.append((fields["event"], json.loads(fields["data"])))
    return events


def test_stream_sends_progress_then_result() -> None:
    with client() as c:
        response = post(c, stream="true")
    assert response.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(response.text)
    assert [name for name, _ in events] == ["progress", "progress", "progress", "result"]
    assert events[1][1] == {"processed_seconds": 1.5, "duration_seconds": 3.0}
    assert events[-1][1]["text"] == "Hola mundo. Adiós."


def test_stream_reports_errors_as_events() -> None:
    with client(StubBackend(decode_error=RuntimeError("boom"))) as c:
        events = parse_sse(post(c, stream="true").text)
    assert events == [("error", {"status": 500, "detail": "transcription failed (RuntimeError)"})]


def test_temp_files_are_removed() -> None:
    import tempfile

    before = set(Path(tempfile.gettempdir()).glob("stt-*"))
    with client() as c:
        post(c)
        post(c, stream="true")
        post(c, language="fr")
    assert set(Path(tempfile.gettempdir()).glob("stt-*")) == before


def test_engine_never_imports_application_infrastructure() -> None:
    script = (
        "import sys\n"
        "for name in ('temporalio', 'sqlalchemy', 'asyncpg', 'mx_transcription', 'mcp'):\n"
        "    sys.modules[name] = None\n"
        "import mx_stt_faster_whisper.server\n"
        "print('ok')\n"
    )
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.real_model
def test_real_tiny_model_transcribes_speech() -> None:
    """Downloads `tiny` (~75 MB). Run with `-m real_model` and SPEECH_SAMPLE=<file>."""
    from mx_stt_faster_whisper.backend import FasterWhisperBackend

    sample = os.environ.get("SPEECH_SAMPLE")
    if not sample:
        pytest.skip("set SPEECH_SAMPLE to an audio file with speech")
    app = create_app(FasterWhisperBackend("tiny", device="cpu"), load_in_background=False)
    with TestClient(app) as c, open(sample, "rb") as fh:
        response = c.post(
            "/v1/audio/transcriptions",
            files={"file": ("sample" + Path(sample).suffix, fh)},
            data={"timestamp_granularities[]": ["segment", "word"]},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["segments"] and body["text"].strip()
    assert body["segments"][0]["words"]
