"""The fetcher never imports application infrastructure, and its name is yt-dlp-clean
outside core (mirrors engines/faster-whisper's isolation test)."""

from __future__ import annotations

import subprocess
import sys
import tomllib
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]


def test_fetcher_never_imports_application_infrastructure() -> None:
    script = (
        "import sys\n"
        "for name in ('temporalio', 'sqlalchemy', 'asyncpg', 'mx_transcription', 'mcp'):\n"
        "    sys.modules[name] = None\n"
        "import mx_fetcher_yt_dlp.server, mx_fetcher_yt_dlp.backend, mx_fetcher_yt_dlp.guard\n"
        "print('ok')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_fetcher_is_its_own_project_and_only_holder_of_yt_dlp() -> None:
    data = tomllib.loads((PROJECT_DIR / "pyproject.toml").read_text())
    deps = {
        d.split("[")[0].split(">=")[0].split("<")[0].strip().lower()
        for d in data["project"]["dependencies"]
    }
    assert "yt-dlp" in deps
    forbidden = {"temporalio", "sqlalchemy", "asyncpg", "alembic", "mx-transcription"}
    assert not deps & forbidden
    root = tomllib.loads((PROJECT_DIR.parents[1] / "pyproject.toml").read_text())
    root_deps = {
        d.split("[")[0].split(">=")[0].split("<")[0].strip().lower()
        for d in root["project"]["dependencies"]
    }
    assert "yt-dlp" not in root_deps
