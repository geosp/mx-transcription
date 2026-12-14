"""The core never loads models or knowledge-processing libraries, and stays independent."""

from __future__ import annotations

import pkgutil
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import yaml

import mx_transcription

ROOT = Path(__file__).resolve().parents[1]
ML_AND_KNOWLEDGE = [
    "torch", "torchaudio", "whisper", "faster_whisper", "ctranslate2", "transformers",
    "sentence_transformers", "pgvector", "numpy", "openai", "ollama", "tqdm",
]  # fmt: skip
BANNED_DEPENDENCIES = {
    "torch", "openai-whisper", "faster-whisper", "ctranslate2", "sentence-transformers",
    "pgvector", "transformers", "numpy", "ollama", "openai", "yt-dlp", "redis",
    "authentik-client", "mcp", "fastmcp",
}  # fmt: skip


def all_modules() -> list[str]:
    prefix = mx_transcription.__name__ + "."
    return sorted(m.name for m in pkgutil.walk_packages(mx_transcription.__path__, prefix))


def test_every_core_module_imports_with_ml_libraries_blocked() -> None:
    modules = all_modules()
    assert "mx_transcription.workers.stt_main" in modules and "mx_transcription.api.app" in modules
    script = "\n".join(
        [
            "import importlib, sys",
            *(f"sys.modules[{name!r}] = None" for name in ML_AND_KNOWLEDGE),
            *(f"importlib.import_module({m!r})" for m in modules),
            "print('ok')",
        ]
    )
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_core_dependencies_exclude_models_knowledge_and_mcp() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    declared = {
        dep.split(">")[0].split("<")[0].split("=")[0].split("[")[0].strip().lower()
        for dep in project["project"]["dependencies"]
    }
    assert not declared & BANNED_DEPENDENCIES


def test_no_imports_from_reference_projects() -> None:
    pattern = re.compile(
        r"^\s*(from|import)\s+(mx_knowledge|mx_tts_engine|mx_tts_mcp|mxwhisper|app)\b", re.M
    )
    offenders = [
        str(p.relative_to(ROOT))
        for p in [*(ROOT / "src").rglob("*.py"), *(ROOT / "engines").rglob("src/**/*.py")]
        if pattern.search(p.read_text())
    ]
    assert offenders == []


def test_engine_service_is_its_own_project() -> None:
    engine = tomllib.loads((ROOT / "engines" / "faster-whisper" / "pyproject.toml").read_text())
    deps = " ".join(engine["project"]["dependencies"])
    assert "faster-whisper" in deps
    for name in ("temporalio", "sqlalchemy", "asyncpg", "mx-transcription"):
        assert name not in deps


def test_fetcher_service_is_its_own_project() -> None:
    fetcher = tomllib.loads((ROOT / "fetchers" / "yt-dlp" / "pyproject.toml").read_text())
    deps = " ".join(fetcher["project"]["dependencies"])
    assert "yt-dlp" in deps
    for name in ("temporalio", "sqlalchemy", "asyncpg", "mx-transcription"):
        assert name not in deps


# Services that hold secrets or data. The fetcher (which holds only its own key but talks
# to the open internet) must share no network with any of them: the egress/fetch split is
# the backstop that keeps a mis- or over-broad SSRF from reaching internal services, even
# a connection made outside the in-process socket guard (R5, R6).
INTERNAL_SERVICES = [
    "postgres", "temporal-postgres", "temporal", "temporal-ui", "migrate",
    "api", "stt-worker", "faster-whisper",
]  # fmt: skip


def test_fetcher_compose_topology_is_egress_only_plus_the_fetch_network() -> None:
    compose = yaml.safe_load((ROOT / "deploy" / "docker-compose.yml").read_text())
    services: dict[str, dict[str, object]] = compose["services"]

    def networks_of(name: str) -> set[str]:
        nets = services.get(name, {}).get("networks") or []
        return set(nets if isinstance(nets, list) else nets)

    assert networks_of("fetcher") == {"egress", "fetch"}
    assert compose["networks"]["fetch"]["internal"] is True
    assert "ports" not in services["fetcher"]  # no host-published port
    for secret_service in INTERNAL_SERVICES:
        # The fetcher shares no network with a secret holder (cpu-worker is the only peer).
        assert networks_of("fetcher") & networks_of(secret_service) == set(), secret_service
