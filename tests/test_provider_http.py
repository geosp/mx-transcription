"""`HttpTranscriptionProvider` against the fake engine (simulated inference, no model)."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from mx_transcription.domain.transcript import RawTranscription
from mx_transcription.transcription.providers.base import (
    EngineInvalidResponse,
    EngineRequestError,
    EngineTimeout,
    EngineUnavailable,
    ProviderRequest,
)
from mx_transcription.transcription.providers.http import (
    HttpTranscriptionProvider,
    VerboseTranscription,
    to_raw,
)
from tests.fakes.engine import KEY, URL, FakeEngine


def provider(engine: FakeEngine, **kw: object) -> HttpTranscriptionProvider:
    return HttpTranscriptionProvider("faster-whisper", URL, api_key=KEY, transport=engine.transport,
                                     **kw)  # type: ignore[arg-type]  # fmt: skip


@pytest.fixture
def audio(tmp_path: Path) -> Path:
    path = tmp_path / "audio.flac"
    path.write_bytes(b"fLaC" + b"\x00" * 100)
    return path


async def test_health_and_capabilities() -> None:
    engine = FakeEngine()
    health = await provider(engine).health()
    assert health.ok and health.model == "fake-whisper-small"
    description = await provider(engine).describe()
    assert description.capabilities.languages == ["en", "es", "pt"]
    assert description.model_version == "rev1"
    engine.health_status = 503
    assert (await provider(engine).health()).ok is False
    engine.down = True
    health = await provider(engine).health()
    assert not health.ok and "unreachable" in (health.detail or "")
    assert URL not in (health.detail or "")


async def test_transcribe_with_words_and_options(audio: Path) -> None:
    engine = FakeEngine()
    raw = await provider(engine).transcribe(
        audio,
        ProviderRequest(
            language="en", word_timestamps=True, options={"beam_size": 3, "initial_prompt": "Hi"}
        ),
    )
    assert isinstance(raw, RawTranscription)
    assert raw.language == "en" and raw.model == "fake-whisper-small"
    assert [s.text for s in raw.segments] == [" Hello world.", " Second line."]
    assert raw.segments[0].words is not None and raw.segments[0].words[1].text == " world."
    assert raw.segments[0].metadata == {"avg_logprob": -0.21, "no_speech_prob": 0.01}
    fields = engine.calls[0].fields
    assert fields["timestamp_granularities[]"] == ["segment", "word"]
    assert fields["language"] == ["en"] and fields["beam_size"] == ["3"]
    assert fields["prompt"] == ["Hi"] and fields["stream"] == ["false"]
    assert engine.calls[0].authorization == f"Bearer {KEY}"


async def test_words_are_dropped_when_not_requested(audio: Path) -> None:
    raw = await provider(FakeEngine()).transcribe(audio, ProviderRequest(None, False))
    assert all(s.words is None for s in raw.segments)


async def test_streamed_progress(audio: Path) -> None:
    engine = FakeEngine()
    seen: list[tuple[float, float | None]] = []

    async def on_progress(processed: float, total: float | None) -> None:
        seen.append((processed, total))

    raw = await provider(engine).transcribe(
        audio, ProviderRequest(None, True), on_progress=on_progress
    )
    assert engine.calls[0].fields["stream"] == ["true"]
    assert seen == [(0.0, 2.0), (1.2, 2.0), (2.0, 2.0)]
    assert len(raw.segments) == 2


def test_top_level_words_are_assigned_to_segments() -> None:
    payload = VerboseTranscription.model_validate(
        {
            "language": "en",
            "segments": [
                {"start": 0.0, "end": 1.0, "text": " a b"},
                {"start": 1.0, "end": 2.0, "text": " c"},
            ],
            "words": [
                {"word": " a", "start": 0.0, "end": 0.4},
                {"word": " b", "start": 0.5, "end": 0.9},
                {"word": " c", "start": 1.1, "end": 1.9},
            ],
        }
    )
    raw = to_raw(payload, word_timestamps=True)
    assert [[w.text for w in s.words or []] for s in raw.segments] == [[" a", " b"], [" c"]]


@pytest.mark.parametrize(
    ("setup", "error"),
    [
        ({"down": True}, EngineUnavailable),
        ({"fail_times": 1, "fail_status": 503}, EngineUnavailable),
        ({"fail_times": 1, "fail_status": 500}, EngineUnavailable),
        ({"reject_status": 422}, EngineRequestError),
        ({"garbage": True}, EngineInvalidResponse),
    ],
)
async def test_errors_are_classified(audio: Path, setup: dict[str, object], error: type) -> None:
    engine = FakeEngine(**setup)  # type: ignore[arg-type]
    with pytest.raises(error) as caught:
        await provider(engine).transcribe(audio, ProviderRequest(None, False))
    assert URL not in str(caught.value)


async def test_timeouts(audio: Path) -> None:
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    p = HttpTranscriptionProvider("faster-whisper", URL, transport=httpx.MockTransport(slow))
    with pytest.raises(EngineTimeout):
        await p.transcribe(audio, ProviderRequest(None, False))


async def test_stream_error_event(audio: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/audio/transcriptions":
            text = 'event: error\ndata: {"status": 422, "detail": "audio could not be decoded"}\n\n'
            return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})
        return httpx.Response(404)

    p = HttpTranscriptionProvider("fw", URL, transport=httpx.MockTransport(handler))

    async def ignore(processed: float, total: float | None) -> None:
        return None

    with pytest.raises(EngineRequestError, match="decoded"):
        await p.transcribe(audio, ProviderRequest(None, False), on_progress=ignore)


async def test_stream_closed_without_result_is_an_outage(audio: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        text = 'event: progress\ndata: {"processed_seconds": 1}\n\n'
        return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})

    p = HttpTranscriptionProvider("fw", URL, transport=httpx.MockTransport(handler))

    async def ignore(processed: float, total: float | None) -> None:
        return None

    with pytest.raises(EngineUnavailable, match="without a result"):
        await p.transcribe(audio, ProviderRequest(None, False), on_progress=ignore)
