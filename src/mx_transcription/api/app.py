"""FastAPI application: `/healthz`, `/readyz`, and the versioned `/api/v1/` routes.

Run with `uvicorn mx_transcription.api.app:create_app --factory`. Creating the app fails
fast when `API_KEY` is unset and `ALLOW_UNAUTHENTICATED` is not `true`. The lifespan
connects to PostgreSQL and Temporal, prepares the storage root and seeds `engine_config`
from the environment when its fingerprint changed. Tests pass ready-made `Services`.

The API loads no model and runs no FFmpeg.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from temporalio.client import Client

from mx_transcription import __version__
from mx_transcription.api import auth, engines, transcriptions
from mx_transcription.api.auth import SettingsDep, require_api_key
from mx_transcription.api.errors import ErrorCode, error_responses, install_error_handlers
from mx_transcription.api.services import EngineDirectory, Services, ServicesDep, TemporalGateway
from mx_transcription.config import Settings, get_settings
from mx_transcription.domain.transcript import SCHEMA_VERSION
from mx_transcription.formats import ARTIFACT_FORMATS
from mx_transcription.logging_config import setup_logging
from mx_transcription.media.sniff import ALLOWED_EXTENSIONS
from mx_transcription.persistence.db import create_engine, session_factory
from mx_transcription.persistence.repositories import (
    ArtifactRepository,
    EngineConfigRepository,
    JobRepository,
    SegmentRepository,
)
from mx_transcription.storage.filesystem import FilesystemArtifactStore
from mx_transcription.transcription.capabilities import installed_engines
from mx_transcription.transcription.registry import build_provider

logger = logging.getLogger(__name__)
API_VERSION = "v1"


@asynccontextmanager
async def production_services(settings: Settings) -> AsyncIterator[Services]:
    db_engine = create_engine(settings.database_url)
    try:
        sessions = session_factory(db_engine)
        client = await Client.connect(
            settings.temporal_address, namespace=settings.temporal_namespace
        )
        store = FilesystemArtifactStore(settings.storage_root)
        store.prepare()
        yield Services(
            jobs=JobRepository(sessions),
            segments=SegmentRepository(sessions),
            artifacts=ArtifactRepository(sessions),
            engine_config=EngineConfigRepository(sessions),
            store=store,
            workflows=TemporalGateway(client),
            engines=EngineDirectory(lambda name: build_provider(settings, name)),
            db_engine=db_engine,
        )
    finally:
        await db_engine.dispose()


class Health(BaseModel):
    status: str
    version: str


class Readiness(BaseModel):
    status: str
    checks: dict[str, str]


class VersionOut(BaseModel):
    version: str
    api_version: str
    transcript_schema_version: str


class UploadLimits(BaseModel):
    max_bytes: int
    max_duration_seconds: float
    extensions: list[str]


class UrlIngestionLimits(BaseModel):
    enabled: bool
    max_bytes: int
    max_duration_seconds: float


class Capabilities(BaseModel):
    api_version: str
    version: str
    transcript_schema_version: str
    engines: list[str] = Field(description="Every installed engine, enabled or not.")
    enabled_engines: list[str]
    default_engine: str
    artifact_formats: list[str]
    upload: UploadLimits
    url_ingestion: UrlIngestionLimits


def create_app(settings: Settings | None = None, *, services: Services | None = None) -> FastAPI:
    settings = settings or get_settings()
    settings.check_api_auth()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if services is not None:
            await services.engine_config.seed_from_env(
                settings.enabled_engines, settings.default_engine
            )
            app.state.services = services
            yield
            return
        setup_logging(settings.log_level, settings.log_format)
        async with production_services(settings) as built:
            await built.engine_config.seed_from_env(
                settings.enabled_engines, settings.default_engine
            )
            app.state.services = built
            logger.info("mx-transcription API %s ready", __version__)
            yield

    app = FastAPI(
        title="mx-transcription",
        version=__version__,
        summary="Self-hosted, API-first, model-independent audio and video transcription.",
        lifespan=lifespan,
    )
    app.state.settings = settings
    if settings.cors_origin_list:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origin_list,
            allow_methods=["GET", "POST", "PATCH", "DELETE"],
            allow_headers=[
                "Authorization",
                "X-API-Key",
                "Content-Type",
                "Idempotency-Key",
                "Last-Event-ID",
            ],
        )
    install_error_handlers(app)

    @app.get("/healthz", response_model=Health, tags=["system"], summary="Liveness")
    async def healthz() -> Health:
        return Health(status="ok", version=__version__)

    @app.get(
        "/readyz",
        response_model=Readiness,
        tags=["system"],
        summary="Readiness: database, storage and Temporal reachable",
        responses={503: {"model": Readiness, "description": "Not ready"}},
    )
    async def readyz(services: ServicesDep) -> JSONResponse:
        checks: dict[str, str] = {}
        for name, check in (
            ("database", services.check_database),
            ("storage", services.store.check_writable),
            ("temporal", services.workflows.check),
        ):
            try:
                await check()
                checks[name] = "ok"
            except Exception as exc:
                logger.warning("readiness check %s failed: %s", name, type(exc).__name__)
                checks[name] = "unavailable"
        ready = all(value == "ok" for value in checks.values())
        body = Readiness(status="ready" if ready else "not_ready", checks=checks)
        return JSONResponse(body.model_dump(), status_code=200 if ready else 503)

    @app.get("/api/v1/version", response_model=VersionOut, tags=["system"])
    async def version() -> VersionOut:
        return VersionOut(
            version=__version__, api_version=API_VERSION, transcript_schema_version=SCHEMA_VERSION
        )

    @app.get(
        "/api/v1/capabilities",
        response_model=Capabilities,
        tags=["system"],
        dependencies=[Depends(require_api_key)],
        responses=error_responses(ErrorCode.UNAUTHORIZED),
        summary="What this deployment accepts; per-engine detail is under /api/v1/engines",
    )
    async def capabilities(current: SettingsDep, services: ServicesDep) -> Capabilities:
        config = await services.engine_config.require()
        return Capabilities(
            api_version=API_VERSION,
            version=__version__,
            transcript_schema_version=SCHEMA_VERSION,
            engines=installed_engines(),
            enabled_engines=config.enabled_engines,
            default_engine=config.default_engine,
            artifact_formats=list(ARTIFACT_FORMATS),
            upload=UploadLimits(
                max_bytes=current.max_upload_bytes,
                max_duration_seconds=current.max_media_duration_sec,
                extensions=list(ALLOWED_EXTENSIONS),
            ),
            url_ingestion=UrlIngestionLimits(
                enabled=current.url_ingestion_ready,
                max_bytes=current.max_upload_bytes,
                max_duration_seconds=current.max_media_duration_sec,
            ),
        )

    app.include_router(auth.router)
    app.include_router(engines.router)
    app.include_router(transcriptions.router)
    return app
