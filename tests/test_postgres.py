"""Migrations and repositories on a real PostgreSQL (`-m postgres`, POSTGRES_TEST_URL).

    POSTGRES_TEST_URL=postgresql+asyncpg://user:pass@127.0.0.1:5543/db \\
        uv run pytest -m postgres

The database is reset to an empty schema with `alembic downgrade base`, then upgraded
with `alembic upgrade head`, so the migration itself is under test.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import text

from mx_transcription.persistence.db import create_engine, session_factory
from tests import test_repositories as suite

pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[1]


def alembic(url: str, *args: str) -> None:
    subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=ROOT,
        env={**os.environ, "DATABASE_URL": url},
        check=True,
        capture_output=True,
    )


@pytest.fixture(scope="module")
def pg_url() -> str:
    url = os.environ.get("POSTGRES_TEST_URL")
    if not url:
        pytest.skip("set POSTGRES_TEST_URL")
    alembic(url, "downgrade", "base")
    alembic(url, "upgrade", "head")
    alembic(url, "check")
    return url


@pytest_asyncio.fixture
async def pg_sessions(pg_url: str) -> AsyncIterator[Any]:
    engine = create_engine(pg_url)
    yield session_factory(engine)
    await engine.dispose()


async def test_schema_has_no_vector_extension(pg_sessions: Any) -> None:
    async with pg_sessions() as session:
        extensions = (await session.execute(text("SELECT extname FROM pg_extension"))).scalars()
        assert "vector" not in set(extensions)
        tables = (
            await session.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
            )
        ).scalars()
        assert set(tables) >= {"transcription_jobs", "transcript_segments", "artifacts",
                               "engine_config", "alembic_version"}  # fmt: skip


async def test_job_lifecycle(pg_sessions: Any) -> None:
    await suite.run_job_lifecycle(pg_sessions)


async def test_url_source_fields(pg_sessions: Any) -> None:
    await suite.run_url_source_fields(pg_sessions)


async def test_running_mark_rejects_cancelled_and_missing_jobs(pg_sessions: Any) -> None:
    await suite.run_running_mark_rejects_cancelled_and_missing_jobs(pg_sessions)


async def test_idempotency_key_is_unique(pg_sessions: Any) -> None:
    await suite.run_idempotency(pg_sessions)


async def test_segments_and_artifacts(pg_sessions: Any) -> None:
    await suite.run_segments_and_artifacts(pg_sessions)


async def test_engine_config(pg_sessions: Any) -> None:
    await suite.run_engine_config(pg_sessions)
