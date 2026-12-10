"""An in-memory STT engine speaking the `http-stt-v1` contract, for `httpx.MockTransport`.

It stands in for `engines/faster-whisper` so the core's tests need no model, GPU or
network. Tests flip its behaviour: take it down (connection refused or 503), make it
reject requests (422), answer garbage, or fail a number of times before succeeding.
Every transcription request is recorded with its form fields.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from typing import Any

import httpx

from mx_transcription.transcription.capabilities import WHISPER_OPTIONS

URL = "http://faster-whisper.test:8191"
KEY = "engine-key"

DEFAULT_SEGMENTS: list[dict[str, Any]] = [
    {
        "id": 0, "start": 0.0, "end": 1.2, "text": " Hello world.", "avg_logprob": -0.21,
        "no_speech_prob": 0.01,
        "words": [
            {"word": " Hello", "start": 0.0, "end": 0.5, "probability": 0.93},
            {"word": " world.", "start": 0.6, "end": 1.2, "probability": 0.88},
        ],
    },
    {
        "id": 1, "start": 1.3, "end": 2.0, "text": " Second line.", "avg_logprob": -0.3,
        "words": [
            {"word": " Second", "start": 1.3, "end": 1.6, "probability": 0.9},
            {"word": " line.", "start": 1.6, "end": 2.0, "probability": 0.91},
        ],
    },
]  # fmt: skip


@dataclass
class TranscriptionCall:
    fields: dict[str, list[str]]
    file_bytes: int
    authorization: str | None


@dataclass
class FakeEngine:
    model: str = "fake-whisper-small"
    languages: list[str] = field(default_factory=lambda: ["en", "es", "pt"])
    word_timestamps: bool = True
    segments: list[dict[str, Any]] = field(default_factory=lambda: list(DEFAULT_SEGMENTS))
    language: str = "en"
    duration: float = 2.0
    down: bool = False
    health_status: int = 200
    fail_times: int = 0
    fail_status: int = 503
    reject_status: int | None = None
    garbage: bool = False
    delay: float = 0.0
    received: int = 0
    calls: list[TranscriptionCall] = field(default_factory=list)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def capabilities(self) -> dict[str, Any]:
        return {
            "engine": "faster-whisper",
            "model": self.model,
            "model_version": "rev1",
            "capabilities": {
                "languages": self.languages,
                "language_detection": True,
                "segment_timestamps": True,
                "word_timestamps": self.word_timestamps,
                "speaker_diarization": False,
                "translation": False,
                "options": {k: v.model_dump() for k, v in WHISPER_OPTIONS.items()},
                "progress_events": True,
            },
        }

    def verbose(self, word_timestamps: bool) -> dict[str, Any]:
        segments = []
        for seg in self.segments:
            item = {k: v for k, v in seg.items() if k != "words"}
            if word_timestamps and "words" in seg:
                item["words"] = seg["words"]
            segments.append(item)
        return {
            "task": "transcribe",
            "language": self.language,
            "language_probability": 0.97,
            "duration": self.duration,
            "text": "".join(s["text"] for s in self.segments).strip(),
            "segments": segments,
            "model": self.model,
            "model_version": "rev1",
            "inference_seconds": 0.42,
        }

    async def handle(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        if request.url.path == "/health":
            return httpx.Response(
                self.health_status,
                json={
                    "status": "ok" if self.health_status == 200 else "loading",
                    "model": self.model,
                },
            )
        if request.headers.get("authorization") != f"Bearer {KEY}":
            return httpx.Response(401, json={"detail": "missing or invalid engine API key"})
        if request.url.path == "/v1/capabilities":
            return httpx.Response(200, json=self.capabilities())
        if request.url.path == "/v1/audio/transcriptions":
            self.received += 1
            if self.delay:
                await asyncio.sleep(self.delay)
            return self.transcribe(request)
        return httpx.Response(404, json={"detail": "not found"})

    def transcribe(self, request: httpx.Request) -> httpx.Response:
        body = request.read()
        fields = parse_form(request.headers["content-type"], body)
        file_bytes = len(body)
        self.calls.append(
            TranscriptionCall(fields, file_bytes, request.headers.get("authorization"))
        )
        if self.fail_times > 0:
            self.fail_times -= 1
            return httpx.Response(self.fail_status, json={"detail": "engine overloaded"})
        if self.reject_status is not None:
            return httpx.Response(self.reject_status, json={"detail": "audio could not be decoded"})
        if self.garbage:
            return httpx.Response(200, json={"unexpected": True})
        words = "word" in fields.get("timestamp_granularities[]", [])
        result = self.verbose(words)
        if fields.get("stream") == ["true"]:
            events = [
                ("progress", {"processed_seconds": 0.0, "duration_seconds": self.duration}),
                *[
                    ("progress", {"processed_seconds": s["end"], "duration_seconds": self.duration})
                    for s in self.segments
                ],
                ("result", result),
            ]
            text = ": keepalive\n\n" + "".join(
                f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events
            )
            return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json=result)


def parse_form(content_type: str, body: bytes) -> dict[str, list[str]]:
    """Text fields of a multipart body (enough for assertions)."""
    boundary = content_type.split("boundary=")[1].encode()
    fields: dict[str, list[str]] = {}
    for part in body.split(b"--" + boundary):
        match = re.search(rb'name="([^"]+)"(?!; filename)', part)
        if not match or b"filename=" in part.split(b"\r\n\r\n", 1)[0]:
            continue
        value = part.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n", 1)[0]
        fields.setdefault(match.group(1).decode(), []).append(value.decode())
    return fields
