"""Capability checks and settings validation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mx_transcription.config import ConfigError, Settings
from mx_transcription.transcription.capabilities import (
    ENGINES,
    EngineCapabilities,
    UnsupportedCapabilityError,
    check_request,
    installed_engine,
)

CAPS = ENGINES["faster-whisper"].declared


def test_valid_requests_pass() -> None:
    check_request("fw", CAPS, language=None, word_timestamps=True, options={"beam_size": 5})
    check_request("fw", CAPS, language="es", word_timestamps=False, options={"vad_filter": True})


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"language": "xx"}, "does not support language 'xx'"),
        ({"options": {"best_of": 3}}, "does not support options"),
        ({"options": {"beam_size": 0}}, "at least 1"),
        ({"options": {"beam_size": 2.5}}, "integer"),
        ({"options": {"beam_size": True}}, "integer"),
        ({"options": {"temperature": "hot"}}, "number"),
        ({"options": {"vad_filter": "yes"}}, "boolean"),
        ({"options": {"initial_prompt": "x" * 1001}}, "at most 1000"),
        ({"speaker_diarization": True}, "diarization"),
    ],
)
def test_unsupported_requests_fail_explicitly(kwargs: dict[str, Any], message: str) -> None:
    call: dict[str, Any] = {"language": None, "word_timestamps": False, **kwargs}
    with pytest.raises(UnsupportedCapabilityError, match=message):
        check_request("fw", CAPS, **call)


def test_engines_without_word_timestamps_or_detection() -> None:
    limited = EngineCapabilities(
        languages=["en"], language_detection=False, segment_timestamps=True, word_timestamps=False
    )
    with pytest.raises(UnsupportedCapabilityError, match="word timestamps"):
        check_request("x", limited, language="en", word_timestamps=True)
    with pytest.raises(UnsupportedCapabilityError, match="cannot detect"):
        check_request("x", limited, language=None, word_timestamps=False)


def test_installed_engine_table() -> None:
    row = installed_engine("faster-whisper")
    assert row.provider == "http-stt-v1"
    assert "es" in row.declared.languages and row.declared.speaker_diarization is False


def test_settings_reject_unknown_or_disabled_default(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="unknown engine"):
        Settings(stt_enabled_engines="whisper.cpp")
    with pytest.raises(ConfigError, match="unknown engine"):
        Settings(stt_default_engine="nope")
    settings = Settings(api_key="a, b ,", admin_api_key="z")
    assert settings.api_keys == ["a", "b"] and settings.admin_api_keys == ["z"]
    with pytest.raises(ConfigError, match="API_KEY"):
        Settings().check_api_auth()
    Settings(allow_unauthenticated=True).check_api_auth()
    assert "api_key" not in repr(settings) and "a, b" not in repr(settings)


def test_url_ingestion_flag_follows_the_fetcher(monkeypatch: pytest.MonkeyPatch) -> None:
    assert Settings(api_key="k").url_ingestion_ready is False  # no fetcher: off by default
    assert Settings(api_key="k", fetcher_url="http://fetcher:8192").url_ingestion_ready
    disabled = Settings(api_key="k", fetcher_url="http://f", url_ingestion_enabled=False)
    assert disabled.url_ingestion_ready is False
    assert Settings(api_key="k", url_ingestion_enabled=True).url_ingestion_ready is False
    assert Settings(api_key="k", fetcher_url="  ").url_ingestion_ready is False
    # An empty env value (what compose passes for unset optionals) means unset (D7).
    monkeypatch.setenv("URL_INGESTION_ENABLED", "")
    assert Settings(api_key="k").url_ingestion_enabled is None
