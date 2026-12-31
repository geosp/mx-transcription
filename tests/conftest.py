"""Shared fixtures: SQLite-backed repositories, a temp storage root, the fake engine, and
an API client running the real app (lifespan included) in process."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncEngine

from mx_transcription.api.app import create_app
from mx_transcription.api.services import EngineDirectory, Services
from mx_transcription.config import Settings
from mx_transcription.persistence.db import create_all, create_engine, session_factory
from mx_transcription.persistence.repositories import (
    ArtifactRepository,
    EngineConfigRepository,
    JobRepository,
    SegmentRepository,
)
from mx_transcription.storage.filesystem import FilesystemArtifactStore
from mx_transcription.transcription.registry import build_provider
from tests.fakes import engine as fake_engine_module
from tests.fakes.engine import FakeEngine
from tests.fakes.fetcher import FakeFetcher
from tests.fakes.workflows import RecordingGateway

API_KEY = "test-key"
ADMIN_KEY = "admin-key"
AUTH = {"Authorization": f"Bearer {API_KEY}"}
ADMIN = {"Authorization": f"Bearer {ADMIN_KEY}"}


def make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": f"sqlite+aiosqlite:///{tmp_path / 'state.db'}",
        "storage_root": tmp_path / "storage",
        "api_key": API_KEY,
        "admin_api_key": ADMIN_KEY,
        "stt_faster_whisper_url": fake_engine_module.URL,
        "stt_faster_whisper_api_key": fake_engine_module.KEY,
        "max_upload_bytes": 5 * 1024 * 1024,
        **overrides,
    }
    return Settings(**values)


def lose_start_ack(gateway: RecordingGateway, monkeypatch: pytest.MonkeyPatch) -> None:
    start = gateway.start_transcription

    async def lose_reply(job: Any) -> None:
        await start(job)
        raise TimeoutError("start acknowledgement lost")

    monkeypatch.setattr(gateway, "start_transcription", lose_reply)


def stub_race_lookups(services: Services, monkeypatch: pytest.MonkeyPatch) -> None:
    """Miss every pre-insert key lookup so the next submission reaches the insert-race path."""
    real_get = services.jobs.get_by_idempotency_key
    real_create = services.jobs.create
    insert_attempted = False

    async def create(values: dict[str, Any]) -> Any:
        nonlocal insert_attempted
        insert_attempted = True
        return await real_create(values)

    async def get(key: str) -> Any:
        if not insert_attempted:
            return None
        return await real_get(key)

    monkeypatch.setattr(services.jobs, "create", create)
    monkeypatch.setattr(services.jobs, "get_by_idempotency_key", get)


async def drift_default_engine(services: Services) -> None:
    await services.engine_config.update(lambda current: (current.enabled_engines, "gone-engine"))


async def allow_any_gate(*args: Any, **kwargs: Any) -> None:
    return None


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


@pytest_asyncio.fixture
async def db_engine(settings: Settings) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(settings.database_url)
    await create_all(engine)
    yield engine
    await engine.dispose()


@pytest.fixture
def sessions(db_engine: AsyncEngine) -> Any:
    return session_factory(db_engine)


@pytest.fixture
def store(settings: Settings) -> FilesystemArtifactStore:
    store = FilesystemArtifactStore(settings.storage_root)
    store.prepare()
    return store


@pytest.fixture
def fake_engine() -> FakeEngine:
    return FakeEngine()


@pytest.fixture
def fake_fetcher() -> FakeFetcher:
    return FakeFetcher()


@pytest.fixture
def gateway() -> RecordingGateway:
    return RecordingGateway()


@pytest.fixture
def services(
    settings: Settings,
    sessions: Any,
    db_engine: AsyncEngine,
    store: FilesystemArtifactStore,
    fake_engine: FakeEngine,
    gateway: RecordingGateway,
) -> Services:
    return Services(
        jobs=JobRepository(sessions),
        segments=SegmentRepository(sessions),
        artifacts=ArtifactRepository(sessions),
        engine_config=EngineConfigRepository(sessions),
        store=store,
        workflows=gateway,
        engines=EngineDirectory(
            lambda name: build_provider(settings, name, transport=fake_engine.transport),
            ttl_sec=0,
        ),
        db_engine=db_engine,
    )


@pytest_asyncio.fixture
async def api(settings: Settings, services: Services) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(settings, services=services)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            yield client
