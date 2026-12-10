"""`HttpTranscriptionProvider`: the core's client for STT engine services (`http-stt-v1`).

The wire contract is documented in docs/engine-contract.md. In short:

- `GET /health`: 200 when the model is loaded and ready, else 503.
- `GET /v1/capabilities`: `{engine, model, model_version, capabilities}`.
- `POST /v1/audio/transcriptions`: multipart, with the OpenAI-compatible fields `file`,
  `language`, `prompt`, `temperature`, `response_format=verbose_json` and
  `timestamp_granularities[]`, plus `beam_size` and `vad_filter` and `stream`. The answer
  is `verbose_json` (segments with optional nested `words`); with `stream=true` it is a
  `text/event-stream` of `progress` events followed by one `result` or `error` event.

Requests carry `Authorization: Bearer <STT_<ENGINE>_API_KEY>` when one is configured.
Engine URLs and error bodies stay out of messages shown to API clients.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError

from mx_transcription.domain.transcript import RawSegment, RawTranscription, RawWord
from mx_transcription.transcription.capabilities import EngineCapabilities
from mx_transcription.transcription.providers.base import (
    EngineDescription,
    EngineHealth,
    EngineInvalidResponse,
    EngineRequestError,
    EngineTimeout,
    EngineUnavailable,
    ProgressCallback,
    ProviderRequest,
)

DETAIL_LIMIT = 300
SEGMENT_METADATA_KEYS = ("avg_logprob", "compression_ratio", "no_speech_prob", "temperature")


class _Wire(BaseModel):
    model_config = ConfigDict(extra="ignore")


class WireWord(_Wire):
    word: str
    start: float
    end: float
    probability: float | None = None


class WireSegment(_Wire):
    id: int | None = None
    start: float
    end: float
    text: str
    words: list[WireWord] | None = None
    speaker: str | None = None
    avg_logprob: float | None = None
    compression_ratio: float | None = None
    no_speech_prob: float | None = None
    temperature: float | None = None


class VerboseTranscription(_Wire):
    task: str | None = None
    language: str | None = None
    language_probability: float | None = None
    duration: float | None = None
    text: str | None = None
    segments: list[WireSegment]
    words: list[WireWord] | None = None
    model: str | None = None
    model_version: str | None = None
    inference_seconds: float | None = None


class WireCapabilities(_Wire):
    engine: str
    model: str | None = None
    model_version: str | None = None
    capabilities: EngineCapabilities


def _detail(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text[:DETAIL_LIMIT] or response.reason_phrase
    if isinstance(body, dict):
        detail = body.get("detail") or body.get("error") or body
        if isinstance(detail, dict):
            detail = detail.get("message") or json.dumps(detail)
        return str(detail)[:DETAIL_LIMIT]
    return str(body)[:DETAIL_LIMIT]


def _raise_for_status(response: httpx.Response) -> None:
    if response.status_code >= 500:
        raise EngineUnavailable(f"engine returned HTTP {response.status_code}: {_detail(response)}")
    if response.status_code >= 400:
        raise EngineRequestError(response.status_code, _detail(response))


def _assign_words(segments: list[WireSegment], words: list[WireWord]) -> list[list[RawWord]]:
    """Give each top-level word to the segment containing its midpoint (OpenAI layout)."""
    buckets: list[list[RawWord]] = [[] for _ in segments]
    if not segments:
        return buckets
    position = 0
    for word in sorted(words, key=lambda w: w.start):
        middle = (word.start + word.end) / 2
        while position < len(segments) - 1 and middle >= segments[position].end:
            position += 1
        buckets[position].append(
            RawWord(text=word.word, start=word.start, end=word.end, probability=word.probability)
        )
    return buckets


def to_raw(payload: VerboseTranscription, *, word_timestamps: bool) -> RawTranscription:
    nested = any(seg.words is not None for seg in payload.segments)
    top_level = (
        _assign_words(payload.segments, payload.words)
        if word_timestamps and not nested and payload.words is not None
        else None
    )
    segments: list[RawSegment] = []
    for position, seg in enumerate(payload.segments):
        words: list[RawWord] | None = None
        if word_timestamps:
            if seg.words is not None:
                words = [
                    RawWord(text=w.word, start=w.start, end=w.end, probability=w.probability)
                    for w in seg.words
                ]
            elif top_level is not None:
                words = top_level[position]
        segments.append(
            RawSegment(
                start=seg.start,
                end=seg.end,
                text=seg.text,
                words=words,
                speaker=seg.speaker,
                metadata={
                    key: getattr(seg, key)
                    for key in SEGMENT_METADATA_KEYS
                    if getattr(seg, key) is not None
                },
            )
        )
    return RawTranscription(
        language=payload.language,
        language_probability=payload.language_probability,
        duration_seconds=payload.duration,
        segments=segments,
        model=payload.model,
        model_version=payload.model_version,
        inference_seconds=payload.inference_seconds,
    )


def form_fields(request: ProviderRequest, *, stream: bool) -> dict[str, str | list[str]]:
    """Form fields for `POST /v1/audio/transcriptions` (a list value repeats the field)."""
    granularities = ["segment", "word"] if request.word_timestamps else ["segment"]
    fields: dict[str, str | list[str]] = {
        "response_format": "verbose_json",
        "timestamp_granularities[]": granularities,
        "stream": "true" if stream else "false",
    }
    if request.language:
        fields["language"] = request.language
    for key, value in request.options.items():
        name = "prompt" if key == "initial_prompt" else key
        fields[name] = json.dumps(value) if isinstance(value, bool) else str(value)
    return fields


class HttpTranscriptionProvider:
    def __init__(
        self,
        name: str,
        base_url: str,
        *,
        api_key: str | None = None,
        request_timeout_sec: float = 4 * 3600.0,
        connect_timeout_sec: float = 10.0,
        control_timeout_sec: float = 5.0,
        use_stream: bool = True,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.request_timeout_sec = request_timeout_sec
        self.connect_timeout_sec = connect_timeout_sec
        self.control_timeout_sec = control_timeout_sec
        self.use_stream = use_stream
        self._transport = transport
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    def _client(self, timeout: httpx.Timeout) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url,
            headers=self._headers,
            timeout=timeout,
            transport=self._transport,
        )

    async def _get(self, path: str) -> httpx.Response:
        try:
            async with self._client(httpx.Timeout(self.control_timeout_sec)) as client:
                return await client.get(path)
        except httpx.TimeoutException as exc:
            raise EngineTimeout(f"engine did not answer {path} in time") from exc
        except httpx.HTTPError as exc:
            raise EngineUnavailable(f"engine unreachable: {type(exc).__name__}") from exc

    async def health(self) -> EngineHealth:
        try:
            response = await self._get("/health")
        except (EngineUnavailable, EngineTimeout) as exc:
            return EngineHealth(ok=False, detail=str(exc))
        try:
            body = response.json()
        except ValueError:
            body = {}
        info = body if isinstance(body, dict) else {}
        if response.status_code != 200:
            status = info.get("status") or f"HTTP {response.status_code}"
            return EngineHealth(ok=False, detail=f"engine health check failed: {status}", info=info)
        return EngineHealth(ok=True, model=info.get("model"), info=info)

    async def describe(self) -> EngineDescription:
        response = await self._get("/v1/capabilities")
        _raise_for_status(response)
        try:
            wire = WireCapabilities.model_validate(response.json())
        except (ValueError, ValidationError) as exc:
            raise EngineInvalidResponse("engine capabilities do not match the contract") from exc
        return EngineDescription(
            engine=wire.engine,
            model=wire.model,
            model_version=wire.model_version,
            capabilities=wire.capabilities,
        )

    async def transcribe(
        self,
        audio: Path,
        request: ProviderRequest,
        *,
        on_progress: ProgressCallback | None = None,
    ) -> RawTranscription:
        stream = self.use_stream and on_progress is not None
        timeout = httpx.Timeout(
            self.request_timeout_sec,
            connect=self.connect_timeout_sec,
            pool=self.connect_timeout_sec,
        )
        started = time.monotonic()
        try:
            async with asyncio.timeout(self.request_timeout_sec):
                with audio.open("rb") as fh:
                    files = {"file": (audio.name, fh, "audio/flac")}
                    data = form_fields(request, stream=stream)
                    async with self._client(timeout) as client:
                        if stream:
                            assert on_progress is not None
                            payload = await self._post_streaming(client, files, data, on_progress)
                        else:
                            response = await client.post(
                                "/v1/audio/transcriptions", files=files, data=data
                            )
                            _raise_for_status(response)
                            payload = response.json()
        except TimeoutError as exc:
            raise EngineTimeout(
                f"engine did not finish within {self.request_timeout_sec:.0f}s"
            ) from exc
        except httpx.TimeoutException as exc:
            raise EngineTimeout("engine request timed out") from exc
        except httpx.HTTPError as exc:
            raise EngineUnavailable(f"engine unreachable: {type(exc).__name__}") from exc
        except ValueError as exc:
            raise EngineInvalidResponse("engine answer is not JSON") from exc
        try:
            verbose = VerboseTranscription.model_validate(payload)
        except ValidationError as exc:
            raise EngineInvalidResponse("engine answer does not match the contract") from exc
        raw = to_raw(verbose, word_timestamps=request.word_timestamps)
        if raw.inference_seconds is None:
            raw = raw.model_copy(update={"inference_seconds": round(time.monotonic() - started, 3)})
        return raw

    async def _post_streaming(
        self,
        client: httpx.AsyncClient,
        files: dict[str, Any],
        data: dict[str, str | list[str]],
        on_progress: ProgressCallback,
    ) -> Any:
        async with client.stream(
            "POST", "/v1/audio/transcriptions", files=files, data=data
        ) as response:
            if response.status_code >= 400:
                await response.aread()
                _raise_for_status(response)
            content_type = response.headers.get("content-type", "")
            if not content_type.startswith("text/event-stream"):
                return json.loads(await response.aread())
            event, lines = "message", []
            async for line in response.aiter_lines():
                if line.startswith(":"):
                    continue
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    lines.append(line[5:].lstrip())
                elif line == "" and lines:
                    body = json.loads("\n".join(lines))
                    if event == "progress":
                        await on_progress(
                            float(body.get("processed_seconds") or 0.0),
                            body.get("duration_seconds"),
                        )
                    elif event == "result":
                        return body
                    elif event == "error":
                        status = int(body.get("status") or 500)
                        detail = str(body.get("detail") or "engine error")[:DETAIL_LIMIT]
                        if status >= 500:
                            raise EngineUnavailable(f"engine failed: {detail}")
                        raise EngineRequestError(status, detail)
                    event, lines = "message", []
        raise EngineUnavailable("engine closed the stream without a result")
