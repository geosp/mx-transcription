"""Process settings, read once from the environment (Pydantic Settings).

Every value comes from an environment variable of the same name, case-insensitive:
`DATABASE_URL`, `STORAGE_ROOT`, `API_KEY` and so on. `deploy/.env.example` documents
them. Engine settings follow mx-tts-engine's model: `STT_ENABLED_ENGINES` and
`STT_DEFAULT_ENGINE` seed the API's `engine_config` row, while engine URLs and engine
credentials (`STT_<ENGINE>_URL`, `STT_<ENGINE>_API_KEY`) are read only from the
environment, so no API caller can point the workers at another host.

Constructing `Settings` raises `ConfigError` for an unknown engine or a default that
is not enabled, so every process fails at startup instead of running with an engine
set it cannot honour.

Adapted from MxWhisper `app/config.py` (00d5f45) and mx-tts-engine
`src/mx_tts_engine/config.py` (9374bcb).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from mx_transcription.transcription.capabilities import CAPABILITIES, installed_engines

MB = 1024 * 1024
GB = 1024 * MB


class ConfigError(RuntimeError):
    """The configuration cannot be used to start the service safely."""


def split_csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def dedupe(names: list[str]) -> list[str]:
    return list(dict.fromkeys(names))


class Settings(BaseSettings):
    # env_ignore_empty: compose passes unset optional settings as ""; treat them as
    # unset so defaults apply instead of failing bool/int parsing (URL ingestion flags).
    model_config = SettingsConfigDict(extra="ignore", frozen=True, env_ignore_empty=True)

    database_url: str = Field(
        default="postgresql+asyncpg://mx_transcription@localhost:5442/mx_transcription",
        repr=False,
    )
    temporal_address: str = "localhost:7253"
    temporal_namespace: str = "default"
    storage_root: Path = Path("data/storage")

    # Comma-separated so keys can rotate. ADMIN_API_KEY guards engine configuration.
    api_key: str = Field(default="", repr=False)
    admin_api_key: str = Field(default="", repr=False)
    allow_unauthenticated: bool = False
    cors_origins: str = ""

    max_upload_bytes: int = Field(default=2 * GB, gt=0)
    max_media_duration_sec: float = Field(default=6 * 3600.0, gt=0)

    stt_enabled_engines: str = "faster-whisper"
    stt_default_engine: str = "faster-whisper"
    stt_faster_whisper_url: str = CAPABILITIES["faster-whisper"].default_url
    stt_faster_whisper_api_key: str = Field(default="", repr=False)
    stt_health_timeout_sec: float = Field(default=3.0, gt=0)
    # An engine call may take minutes for long audio on CPU; this bounds one request.
    stt_request_timeout_sec: float = Field(default=4 * 3600.0, gt=0)
    stt_connect_timeout_sec: float = Field(default=10.0, gt=0)
    # Concurrent engine calls per transcription worker; engines serialize their own inference.
    stt_max_concurrent: int = Field(default=2, gt=0)

    ffmpeg_timeout_sec: float = Field(default=1800.0, gt=0)
    ffprobe_timeout_sec: float = Field(default=60.0, gt=0)

    # URL ingestion. The fetcher URL and its key are environment-only, like engine URLs.
    # FETCHER_URL unset or URL_INGESTION_ENABLED=false disables the feature.
    fetcher_url: str = Field(default="", repr=False)
    fetch_api_key: str = Field(default="", repr=False)
    fetch_timeout_sec: float = Field(default=1800.0, gt=0)
    url_ingestion_enabled: bool | None = None

    log_level: str = "INFO"
    log_format: str = "text"

    @model_validator(mode="after")
    def _check_engines(self) -> Settings:
        installed = set(installed_engines())
        unknown = sorted({*self.enabled_engines, self.default_engine} - installed)
        if unknown:
            raise ConfigError(
                f"unknown engine(s) {unknown} in STT_ENABLED_ENGINES/STT_DEFAULT_ENGINE; "
                f"installed: {', '.join(sorted(installed))}"
            )
        if self.default_engine not in self.enabled_engines:
            raise ConfigError(
                f"STT_DEFAULT_ENGINE={self.default_engine!r} is not in "
                f"STT_ENABLED_ENGINES={self.stt_enabled_engines!r}"
            )
        return self

    @property
    def enabled_engines(self) -> list[str]:
        return dedupe(split_csv(self.stt_enabled_engines))

    @property
    def default_engine(self) -> str:
        return self.stt_default_engine.strip()

    def engine_url(self, engine: str) -> str:
        urls = {"faster-whisper": self.stt_faster_whisper_url}
        try:
            return urls[engine].rstrip("/")
        except KeyError:
            raise ConfigError(f"no URL setting for engine {engine!r}") from None

    def engine_api_key(self, engine: str) -> str | None:
        keys = {"faster-whisper": self.stt_faster_whisper_api_key}
        return keys.get(engine) or None

    @property
    def api_keys(self) -> list[str]:
        return split_csv(self.api_key)

    @property
    def admin_api_keys(self) -> list[str]:
        return split_csv(self.admin_api_key)

    @property
    def cors_origin_list(self) -> list[str]:
        return split_csv(self.cors_origins)

    @property
    def url_ingestion_ready(self) -> bool:
        """URL submission is accepted: a fetcher is configured and nothing disabled it."""
        if self.url_ingestion_enabled is False:
            return False
        return bool(self.fetcher_url.strip())

    def check_api_auth(self) -> None:
        """Refuse to serve the API without a key unless development mode is explicit."""
        if not self.api_keys and not self.allow_unauthenticated:
            raise ConfigError(
                "API_KEY is not set. Set API_KEY (comma-separated for rotation) or, "
                "for local development only, ALLOW_UNAUTHENTICATED=true."
            )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
