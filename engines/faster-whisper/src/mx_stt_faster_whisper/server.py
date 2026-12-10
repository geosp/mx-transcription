"""HTTP speech-to-text engine for mx-transcription (contract `http-stt-v1`).

    ENGINE_MODEL=small python -m mx_stt_faster_whisper.server --port 8191

One model per process. The service knows nothing about Temporal, PostgreSQL, job
records, MCP or mx-knowledge; it turns one audio file into one transcription.

- `GET /health`: 200 once the model is loaded, 503 while loading or after a load error.
  Unauthenticated, so container health checks work; it reveals only the model name.
- `GET /v1/capabilities`: the served model's real capabilities (languages from the
  model, word timestamps, options and their bounds).
- `POST /v1/audio/transcriptions`: multipart with the OpenAI-compatible fields `file`,
  `language`, `prompt`, `temperature`, `response_format` (`verbose_json`, `json`,
  `text`) and `timestamp_granularities[]` (`segment`, `word`), plus `beam_size`,
  `vad_filter` and `stream`. `verbose_json` segments carry their own `words` and the
  top-level `words` list repeats them in OpenAI's layout. With `stream=true` the answer
  is `text/event-stream`: `progress` events (`processed_seconds`, `duration_seconds`)
  as segments decode, then one `result` (the `verbose_json` body) or `error` event
  (`status`, `detail`). If the caller disconnects, decoding stops at the next segment.

Inference runs in a worker thread, one request at a time, so `/health` keeps answering
while a long file decodes. With `ENGINE_API_KEY` set, `/v1/*` requires
`Authorization: Bearer <key>`. Patterns follow mx-tts-engine's engine server
(`tts/server.py`, 9374bcb).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hmac
import json
import logging
import os
import shutil
import tempfile
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from starlette.datastructures import FormData, UploadFile

from mx_stt_faster_whisper.backend import (
    AudioInfo,
    DecodeOptions,
    FasterWhisperBackend,
    ModelInfo,
    SegmentData,
    WhisperBackend,
)

logger = logging.getLogger(__name__)

ENGINE_NAME = "faster-whisper"
KEEPALIVE_SEC = 15.0
RESPONSE_FORMATS = ("verbose_json", "json", "text")
GRANULARITIES = ("segment", "word")
KNOWN_FIELDS = {
    "file", "model", "language", "prompt", "temperature", "response_format",
    "timestamp_granularities[]", "beam_size", "vad_filter", "stream",
}  # fmt: skip
OPTIONS: dict[str, dict[str, Any]] = {
    "beam_size": {"type": "integer", "minimum": 1, "maximum": 10,
                  "description": "Beam search width (default 5)."},
    "temperature": {"type": "number", "minimum": 0.0, "maximum": 1.0,
                    "description": "Sampling temperature (default: fallback schedule from 0)."},
    "vad_filter": {"type": "boolean",
                   "description": "Skip non-speech with Silero VAD before decoding."},
    "initial_prompt": {"type": "string", "max_length": 1000,
                       "description": "Context text to bias vocabulary (form field `prompt`)."},
}  # fmt: skip


@dataclass
class EngineState:
    backend: WhisperBackend
    api_key: str | None
    max_upload_bytes: int
    info: ModelInfo | None = None
    load_error: str | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    busy: bool = False

    def load(self) -> None:
        try:
            self.info = self.backend.load()
            self.load_error = None
            logger.info("model %s loaded on %s", self.info.model, self.info.device)
        except Exception as exc:  # reported by /health; the server keeps running
            logger.exception("model failed to load")
            self.load_error = f"{type(exc).__name__}: {exc}"

    def require_loaded(self) -> ModelInfo:
        if self.info is None:
            detail = self.load_error or "model is loading"
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail)
        return self.info


def _check_auth(state: EngineState, request: Request) -> None:
    if not state.api_key:
        return
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(
        token.strip().encode(), state.api_key.encode()
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing or invalid engine API key")


def _invalid(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail)


def _bool(name: str, value: str) -> bool:
    lowered = value.strip().lower()
    if lowered in ("true", "1", "yes"):
        return True
    if lowered in ("false", "0", "no", ""):
        return False
    raise _invalid(f"{name} must be true or false")


def _number(name: str, value: str, *, integer: bool) -> float:
    spec = OPTIONS[name]
    try:
        number = int(value) if integer else float(value)
    except ValueError:
        raise _invalid(f"{name} must be a{'n integer' if integer else ' number'}") from None
    if not spec["minimum"] <= number <= spec["maximum"]:
        raise _invalid(f"{name} must be between {spec['minimum']} and {spec['maximum']}")
    return number


@dataclass(frozen=True)
class ParsedRequest:
    options: DecodeOptions
    response_format: str
    stream: bool


def parse_request(form: FormData, languages: list[str]) -> ParsedRequest:
    unknown = sorted(set(form.keys()) - KNOWN_FIELDS)
    if unknown:
        raise _invalid(f"unknown field(s) {unknown}")
    response_format = str(form.get("response_format") or "verbose_json")
    if response_format not in RESPONSE_FORMATS:
        raise _invalid(f"response_format must be one of {', '.join(RESPONSE_FORMATS)}")
    granularities = [str(g) for g in form.getlist("timestamp_granularities[]")] or ["segment"]
    if not set(granularities) <= set(GRANULARITIES):
        raise _invalid(f"timestamp_granularities[] must be among {', '.join(GRANULARITIES)}")
    language = str(form.get("language") or "").strip().lower() or None
    if language is not None and language not in languages:
        raise _invalid(f"language {language!r} is not supported by this model")
    prompt = str(form.get("prompt") or "") or None
    if prompt is not None and len(prompt) > OPTIONS["initial_prompt"]["max_length"]:
        raise _invalid("prompt is too long")
    temperature = form.get("temperature")
    beam_size = form.get("beam_size")
    return ParsedRequest(
        options=DecodeOptions(
            language=language,
            word_timestamps="word" in granularities,
            beam_size=int(_number("beam_size", str(beam_size), integer=True)) if beam_size else 5,
            temperature=(
                _number("temperature", str(temperature), integer=False) if temperature else None
            ),
            vad_filter=_bool("vad_filter", str(form.get("vad_filter") or "")),
            initial_prompt=prompt,
        ),
        response_format=response_format,
        stream=_bool("stream", str(form.get("stream") or "")),
    )


def verbose_json(
    info: AudioInfo,
    segments: list[SegmentData],
    *,
    words: bool,
    model: ModelInfo,
    inference_seconds: float,
) -> dict[str, Any]:
    def word_dicts(seg: SegmentData) -> list[dict[str, Any]]:
        return [
            {"word": w.word, "start": w.start, "end": w.end, "probability": w.probability}
            for w in seg.words or []
        ]

    body_segments = []
    for seg in segments:
        item: dict[str, Any] = {
            "id": seg.id,
            "start": seg.start,
            "end": seg.end,
            "text": seg.text,
            "avg_logprob": seg.avg_logprob,
            "compression_ratio": seg.compression_ratio,
            "no_speech_prob": seg.no_speech_prob,
            "temperature": seg.temperature,
        }
        if words:
            item["words"] = word_dicts(seg)
        body_segments.append(item)
    body: dict[str, Any] = {
        "task": "transcribe",
        "language": info.language,
        "language_probability": info.language_probability,
        "duration": info.duration,
        "text": "".join(seg.text for seg in segments).strip(),
        "segments": body_segments,
        "model": model.model,
        "model_version": model.model_version,
        "inference_seconds": round(inference_seconds, 3),
    }
    if words:
        body["words"] = [w for seg in segments for w in word_dicts(seg)]
    return body


def _render(body: dict[str, Any], response_format: str) -> Any:
    if response_format == "text":
        return PlainTextResponse(body["text"])
    if response_format == "json":
        return JSONResponse({"text": body["text"]})
    return JSONResponse(body)


def _decode_status(exc: BaseException) -> tuple[int, str]:
    """422 when the audio itself cannot be decoded, else 500."""
    name = type(exc).__name__
    module = type(exc).__module__
    if module.startswith("av") or "InvalidData" in name:
        return 422, f"audio could not be decoded ({name})"
    return 500, f"transcription failed ({name})"


def sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


async def _receive(request: Request, state: EngineState) -> tuple[FormData, Path]:
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > state.max_upload_bytes + 64 * 1024:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "upload is too large")
    form = await request.form(max_files=1, max_fields=20)
    upload = form.get("file")
    if not isinstance(upload, UploadFile):
        await form.close()
        raise _invalid("missing file")
    if upload.size is not None and upload.size > state.max_upload_bytes:
        await form.close()
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "upload is too large")
    suffix = Path(upload.filename or "audio").suffix[:10]
    fd, name = tempfile.mkstemp(prefix="stt-", suffix=suffix)
    with os.fdopen(fd, "wb") as out:
        await asyncio.to_thread(shutil.copyfileobj, upload.file, out, 1024 * 1024)
    await form.close()
    return form, Path(name)


def create_app(
    backend: WhisperBackend,
    *,
    api_key: str | None = None,
    max_upload_bytes: int = 2 * 1024**3,
    load_in_background: bool = True,
) -> FastAPI:
    state = EngineState(backend=backend, api_key=api_key or None, max_upload_bytes=max_upload_bytes)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if load_in_background:
            threading.Thread(target=state.load, daemon=True).start()
        else:
            state.load()
        yield

    app = FastAPI(title="mx-stt-faster-whisper", version="0.1.0", lifespan=lifespan)
    app.state.engine = state

    @app.get("/health")
    async def health() -> JSONResponse:
        if state.info is None:
            label = "error" if state.load_error else "loading"
            return JSONResponse(
                {"status": label, "engine": ENGINE_NAME, "detail": state.load_error},
                status_code=503,
            )
        return JSONResponse(
            {
                "status": "ok",
                "engine": ENGINE_NAME,
                "model": state.info.model,
                "model_version": state.info.model_version,
                "device": state.info.device,
                "compute_type": state.info.compute_type,
                "busy": state.busy,
            }
        )

    @app.get("/v1/capabilities")
    async def capabilities(request: Request) -> dict[str, Any]:
        _check_auth(state, request)
        info = state.require_loaded()
        return {
            "engine": ENGINE_NAME,
            "model": info.model,
            "model_version": info.model_version,
            "capabilities": {
                "languages": backend.supported_languages(),
                "language_detection": True,
                "segment_timestamps": True,
                "word_timestamps": True,
                "speaker_diarization": False,
                "translation": False,
                "tasks": ["transcribe"],
                "input_formats": ["flac", "wav", "mp3", "ogg"],
                "options": OPTIONS,
                "progress_events": True,
                "max_audio_seconds": None,
            },
        }

    @app.post("/v1/audio/transcriptions")
    async def transcriptions(request: Request) -> Any:
        _check_auth(state, request)
        info = state.require_loaded()
        form, path = await _receive(request, state)
        try:
            parsed = parse_request(form, backend.supported_languages())
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        if parsed.stream:
            return StreamingResponse(
                _stream(state, info, path, parsed),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )
        try:
            async with state.lock:
                state.busy = True
                try:
                    body = await asyncio.to_thread(_run_all, state, info, path, parsed)
                finally:
                    state.busy = False
        except HTTPException:
            raise
        except Exception as exc:
            code, detail = _decode_status(exc)
            logger.warning("transcription failed: %s", detail)
            raise HTTPException(code, detail) from exc
        finally:
            path.unlink(missing_ok=True)
        return _render(body, parsed.response_format)

    return app


def _run_all(state: EngineState, info: ModelInfo, path: Path, parsed: ParsedRequest) -> Any:
    started = time.monotonic()
    audio, segments = state.backend.transcribe(path, parsed.options)
    collected = list(segments)
    return verbose_json(
        audio,
        collected,
        words=parsed.options.word_timestamps,
        model=info,
        inference_seconds=time.monotonic() - started,
    )


async def _stream(
    state: EngineState, info: ModelInfo, path: Path, parsed: ParsedRequest
) -> AsyncIterator[str]:
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue()
    cancel = threading.Event()

    def put(event: str, data: dict[str, Any]) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, (event, data))

    def work() -> None:
        started = time.monotonic()
        try:
            audio, segments = state.backend.transcribe(path, parsed.options)
            put("progress", {"processed_seconds": 0.0, "duration_seconds": audio.duration})
            collected: list[SegmentData] = []
            for seg in segments:
                if cancel.is_set():
                    put("cancelled", {})
                    return
                collected.append(seg)
                put("progress", {"processed_seconds": seg.end, "duration_seconds": audio.duration})
            body = verbose_json(
                audio,
                collected,
                words=parsed.options.word_timestamps,
                model=info,
                inference_seconds=time.monotonic() - started,
            )
            put("result", body)
        except Exception as exc:
            code, detail = _decode_status(exc)
            logger.warning("transcription failed: %s", detail)
            put("error", {"status": code, "detail": detail})

    try:
        async with state.lock:
            state.busy = True
            worker = asyncio.create_task(asyncio.to_thread(work))
            try:
                while True:
                    try:
                        event, data = await asyncio.wait_for(queue.get(), KEEPALIVE_SEC)
                    except TimeoutError:
                        yield ": keepalive\n\n"
                        continue
                    if event == "cancelled":
                        return
                    yield sse(event, data)
                    if event in ("result", "error"):
                        return
            finally:
                cancel.set()
                with contextlib.suppress(Exception):
                    await asyncio.shield(worker)
                state.busy = False
    finally:
        path.unlink(missing_ok=True)


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="mx-transcription faster-whisper engine")
    parser.add_argument("--host", default=os.environ.get("ENGINE_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("ENGINE_PORT", "8191")))
    parser.add_argument(
        "--fetch-only",
        action="store_true",
        help="download ENGINE_MODEL into ENGINE_MODEL_DIR and exit (for offline engines)",
    )
    args = parser.parse_args()
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    model_name = os.environ.get("ENGINE_MODEL", "small")
    model_dir = os.environ.get("ENGINE_MODEL_DIR") or None
    if args.fetch_only:
        from faster_whisper.utils import download_model

        path = download_model(model_name, cache_dir=model_dir)
        logger.info("model %s is available at %s", model_name, path)
        return
    api_key = os.environ.get("ENGINE_API_KEY") or None
    if api_key is None:
        logger.warning("ENGINE_API_KEY is not set: /v1/* is unauthenticated")
    backend = FasterWhisperBackend(
        model_name,
        device=os.environ.get("ENGINE_DEVICE", "auto"),
        compute_type=os.environ.get("ENGINE_COMPUTE_TYPE", "default"),
        cpu_threads=int(os.environ.get("ENGINE_CPU_THREADS", "0")),
        download_root=model_dir,
    )
    app = create_app(
        backend,
        api_key=api_key,
        max_upload_bytes=int(os.environ.get("ENGINE_MAX_UPLOAD_BYTES", str(2 * 1024**3))),
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
