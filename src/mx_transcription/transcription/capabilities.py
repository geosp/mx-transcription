"""Engine capabilities and the static table of installed engines.

An engine is *installed* when it has a row in `ENGINES`. The row names the engine,
its default URL and the capabilities its provider can offer at most (`declared`).
A running engine service reports the capabilities of the model it actually serves at
`GET /v1/capabilities` (an English-only model supports only `en`, for example); the
API validates submissions against that live answer and shows `declared` only while
the engine cannot be reached.

Every request is checked here before any work is accepted. An unsupported language,
option or capability is an explicit `UnsupportedCapabilityError`; nothing is ever
silently dropped or substituted.

Pattern adapted from mx-tts-engine `tts/engines/capabilities.py` (9374bcb).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

OptionType = Literal["integer", "number", "boolean", "string"]


class OptionSpec(BaseModel):
    """One engine-specific option a request may set in `options`."""

    model_config = ConfigDict(extra="ignore")

    type: OptionType
    description: str = ""
    minimum: float | None = None
    maximum: float | None = None
    max_length: int | None = None


class EngineCapabilities(BaseModel):
    """What an engine can do. Engines serve this shape at `GET /v1/capabilities`."""

    model_config = ConfigDict(extra="ignore")

    languages: list[str] = Field(description="ISO 639-1 codes (plus `haw`, `yue`) accepted.")
    language_detection: bool = Field(description="Detects the language when none is given.")
    segment_timestamps: bool
    word_timestamps: bool
    speaker_diarization: bool = False
    translation: bool = False
    tasks: list[str] = Field(default_factory=lambda: ["transcribe"])
    input_formats: list[str] = Field(
        default_factory=lambda: ["flac", "wav"],
        description="Audio formats the engine accepts; the core sends 16 kHz mono FLAC.",
    )
    options: dict[str, OptionSpec] = Field(default_factory=dict)
    progress_events: bool = Field(
        default=False, description="Streams progress events while transcribing."
    )
    max_audio_seconds: float | None = None


# Whisper's language set (openai/whisper `tokenizer.LANGUAGES`; `yue` needs large-v3).
WHISPER_LANGUAGES: tuple[str, ...] = (
    "af", "am", "ar", "as", "az", "ba", "be", "bg", "bn", "bo", "br", "bs", "ca", "cs",
    "cy", "da", "de", "el", "en", "es", "et", "eu", "fa", "fi", "fo", "fr", "gl", "gu",
    "ha", "haw", "he", "hi", "hr", "ht", "hu", "hy", "id", "is", "it", "ja", "jw", "ka",
    "kk", "km", "kn", "ko", "la", "lb", "ln", "lo", "lt", "lv", "mg", "mi", "mk", "ml",
    "mn", "mr", "ms", "mt", "my", "ne", "nl", "nn", "no", "oc", "pa", "pl", "ps", "pt",
    "ro", "ru", "sa", "sd", "si", "sk", "sl", "sn", "so", "sq", "sr", "su", "sv", "sw",
    "ta", "te", "tg", "th", "tk", "tl", "tr", "tt", "uk", "ur", "uz", "vi", "yi", "yo",
    "zh", "yue",
)  # fmt: skip

WHISPER_OPTIONS: dict[str, OptionSpec] = {
    "beam_size": OptionSpec(
        type="integer", minimum=1, maximum=10, description="Beam search width (default 5)."
    ),
    "temperature": OptionSpec(
        type="number", minimum=0.0, maximum=1.0, description="Sampling temperature (default 0)."
    ),
    "vad_filter": OptionSpec(
        type="boolean", description="Skip non-speech with Silero VAD before decoding."
    ),
    "initial_prompt": OptionSpec(
        type="string", max_length=1000, description="Context text to bias vocabulary."
    ),
}


@dataclass(frozen=True)
class InstalledEngine:
    name: str
    provider: str
    description: str
    default_url: str
    declared: EngineCapabilities


ENGINES: Mapping[str, InstalledEngine] = MappingProxyType(
    {
        "faster-whisper": InstalledEngine(
            name="faster-whisper",
            provider="http-stt-v1",
            description="Whisper models on CTranslate2 (faster-whisper), CPU or CUDA.",
            default_url="http://localhost:8191",
            declared=EngineCapabilities(
                languages=list(WHISPER_LANGUAGES),
                language_detection=True,
                segment_timestamps=True,
                word_timestamps=True,
                speaker_diarization=False,
                translation=False,
                tasks=["transcribe"],
                input_formats=["flac", "wav", "mp3", "ogg"],
                options=WHISPER_OPTIONS,
                progress_events=True,
            ),
        ),
    }
)
CAPABILITIES = ENGINES


class UnknownEngineError(ValueError):
    """The engine name has no row in the table."""


class UnsupportedCapabilityError(ValueError):
    """A request asked for something the engine does not support."""


def installed_engines() -> list[str]:
    return sorted(ENGINES)


def installed_engine(name: str) -> InstalledEngine:
    try:
        return ENGINES[name]
    except KeyError:
        raise UnknownEngineError(
            f"unknown engine {name!r}; installed: {', '.join(installed_engines())}"
        ) from None


def check_request(
    engine: str,
    caps: EngineCapabilities,
    *,
    language: str | None,
    word_timestamps: bool,
    speaker_diarization: bool = False,
    options: Mapping[str, Any] | None = None,
) -> None:
    """Raise `UnsupportedCapabilityError` naming the first unsupported part of a request."""
    if language is None:
        if not caps.language_detection:
            raise UnsupportedCapabilityError(
                f"engine {engine!r} cannot detect the language; set language"
            )
    elif language not in caps.languages:
        raise UnsupportedCapabilityError(
            f"engine {engine!r} does not support language {language!r}"
        )
    if word_timestamps and not caps.word_timestamps:
        raise UnsupportedCapabilityError(f"engine {engine!r} does not produce word timestamps")
    if speaker_diarization and not caps.speaker_diarization:
        raise UnsupportedCapabilityError(f"engine {engine!r} does not support speaker diarization")
    check_options(engine, caps, options or {})


def check_options(engine: str, caps: EngineCapabilities, options: Mapping[str, Any]) -> None:
    unknown = sorted(set(options) - set(caps.options))
    if unknown:
        allowed = ", ".join(sorted(caps.options)) or "none"
        raise UnsupportedCapabilityError(
            f"engine {engine!r} does not support options {unknown}; allowed: {allowed}"
        )
    for key, value in options.items():
        _check_option(key, caps.options[key], value)


def _check_option(key: str, spec: OptionSpec, value: Any) -> None:
    def fail(reason: str) -> UnsupportedCapabilityError:
        return UnsupportedCapabilityError(f"option {key!r} {reason}")

    if spec.type == "boolean":
        if not isinstance(value, bool):
            raise fail("must be a boolean")
        return
    if spec.type == "string":
        if not isinstance(value, str):
            raise fail("must be a string")
        if spec.max_length is not None and len(value) > spec.max_length:
            raise fail(f"must be at most {spec.max_length} characters")
        return
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise fail(f"must be a{'n integer' if spec.type == 'integer' else ' number'}")
    if spec.type == "integer" and not isinstance(value, int):
        raise fail("must be an integer")
    if spec.minimum is not None and value < spec.minimum:
        raise fail(f"must be at least {spec.minimum:g}")
    if spec.maximum is not None and value > spec.maximum:
        raise fail(f"must be at most {spec.maximum:g}")
