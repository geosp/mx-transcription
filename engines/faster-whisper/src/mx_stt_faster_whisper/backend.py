"""The model behind the engine server: a small interface and its faster-whisper implementation.

`WhisperBackend` is what the server calls. `FasterWhisperBackend` loads a CTranslate2
Whisper model with faster-whisper (CPU int8 or CUDA float16) and yields segments lazily,
so the server can report progress while decoding and stop early when the caller goes
away. Tests use a stub backend, so the server's tests need no model download.

faster-whisper is imported only inside `load()`, so importing this module is cheap.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol


@dataclass(frozen=True)
class WordData:
    word: str
    start: float
    end: float
    probability: float | None


@dataclass(frozen=True)
class SegmentData:
    id: int
    start: float
    end: float
    text: str
    words: list[WordData] | None = None
    avg_logprob: float | None = None
    compression_ratio: float | None = None
    no_speech_prob: float | None = None
    temperature: float | None = None


@dataclass(frozen=True)
class AudioInfo:
    language: str | None
    language_probability: float | None
    duration: float


@dataclass(frozen=True)
class DecodeOptions:
    language: str | None = None
    word_timestamps: bool = False
    beam_size: int = 5
    temperature: float | None = None
    vad_filter: bool = False
    initial_prompt: str | None = None


@dataclass
class ModelInfo:
    model: str
    model_version: str | None = None
    device: str | None = None
    compute_type: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class WhisperBackend(Protocol):
    def load(self) -> ModelInfo: ...

    def supported_languages(self) -> list[str]: ...

    def transcribe(
        self, audio_path: Path, options: DecodeOptions
    ) -> tuple[AudioInfo, Iterator[SegmentData]]: ...


_SNAPSHOT = re.compile(r"snapshots/([0-9a-f]{7,64})/?$")


class FasterWhisperBackend:
    def __init__(
        self,
        model: str,
        *,
        device: str = "auto",
        compute_type: str = "default",
        cpu_threads: int = 0,
        download_root: str | None = None,
    ) -> None:
        self.model_name = model
        self.device = device
        self.compute_type = compute_type
        self.cpu_threads = cpu_threads
        self.download_root = download_root
        self._model: Any = None

    def load(self) -> ModelInfo:
        import faster_whisper
        from faster_whisper import WhisperModel
        from faster_whisper.utils import download_model

        path = self.model_name
        if not Path(path).is_dir():
            # With HF_HUB_OFFLINE=1 (no network) this only resolves an already fetched model.
            offline = os.environ.get("HF_HUB_OFFLINE", "").lower() in ("1", "true", "yes")
            path = download_model(
                self.model_name, cache_dir=self.download_root, local_files_only=offline
            )
        self._model = WhisperModel(
            path,
            device=self.device,
            compute_type=self.compute_type,
            cpu_threads=self.cpu_threads,
        )
        snapshot = _SNAPSHOT.search(str(path))
        model = self._model.model
        return ModelInfo(
            model=self.model_name,
            model_version=snapshot.group(1) if snapshot else None,
            device=getattr(model, "device", self.device),
            compute_type=getattr(model, "compute_type", self.compute_type),
            extra={"faster_whisper": faster_whisper.__version__},
        )

    def supported_languages(self) -> list[str]:
        assert self._model is not None, "load() first"
        return sorted(self._model.supported_languages)

    def transcribe(
        self, audio_path: Path, options: DecodeOptions
    ) -> tuple[AudioInfo, Iterator[SegmentData]]:
        assert self._model is not None, "load() first"
        kwargs: dict[str, Any] = {
            "language": options.language,
            "task": "transcribe",
            "beam_size": options.beam_size,
            "word_timestamps": options.word_timestamps,
            "vad_filter": options.vad_filter,
            "initial_prompt": options.initial_prompt,
        }
        if options.temperature is not None:
            kwargs["temperature"] = options.temperature
        segments, info = self._model.transcribe(str(audio_path), **kwargs)

        def generate() -> Iterator[SegmentData]:
            for seg in segments:
                yield SegmentData(
                    id=seg.id,
                    start=seg.start,
                    end=seg.end,
                    text=seg.text,
                    words=(
                        [WordData(w.word, w.start, w.end, w.probability) for w in seg.words]
                        if seg.words is not None
                        else None
                    ),
                    avg_logprob=seg.avg_logprob,
                    compression_ratio=seg.compression_ratio,
                    no_speech_prob=seg.no_speech_prob,
                    temperature=seg.temperature,
                )

        return AudioInfo(info.language, info.language_probability, info.duration), generate()
