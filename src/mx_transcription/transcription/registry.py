"""Build the provider for an installed engine from settings (env-only URLs and keys)."""

from __future__ import annotations

import httpx

from mx_transcription.config import Settings
from mx_transcription.transcription.capabilities import installed_engine
from mx_transcription.transcription.providers.base import TranscriptionProvider
from mx_transcription.transcription.providers.http import HttpTranscriptionProvider


def build_provider(
    settings: Settings,
    engine: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> TranscriptionProvider:
    row = installed_engine(engine)
    if row.provider != "http-stt-v1":
        raise ValueError(f"no provider implementation for {row.provider!r}")
    return HttpTranscriptionProvider(
        engine,
        settings.engine_url(engine),
        api_key=settings.engine_api_key(engine),
        request_timeout_sec=settings.stt_request_timeout_sec,
        connect_timeout_sec=settings.stt_connect_timeout_sec,
        control_timeout_sec=settings.stt_health_timeout_sec,
        transport=transport,
    )
