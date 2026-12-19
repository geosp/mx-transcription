"""Backends the routes use, built once in the app lifespan and held on `app.state`.

Tests build `Services` from SQLite repositories, a temp-dir store, a recording workflow
gateway and fake providers, so routes never construct clients themselves.

`TemporalGateway` starts and cancels workflows by name, without importing worker code.
`EngineDirectory` answers health and live-capability questions for installed engines,
caching capabilities for a few seconds so a burst of submissions does not hammer an
engine.

Adapted from mx-tts-engine `api/services.py` (9374bcb).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Protocol

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncEngine
from temporalio.client import Client
from temporalio.common import WorkflowIDReusePolicy
from temporalio.service import RPCError, RPCStatusCode

from mx_transcription.persistence.db import ping
from mx_transcription.persistence.repositories import (
    ArtifactRepository,
    EngineConfigRepository,
    JobRepository,
    SegmentRepository,
)
from mx_transcription.storage.base import ArtifactStore
from mx_transcription.transcription.providers.base import (
    EngineDescription,
    EngineError,
    EngineHealth,
    TranscriptionProvider,
)
from mx_transcription.workers.types import (
    CPU_TASK_QUEUE,
    TRANSCRIPTION_WORKFLOW,
    TranscriptionInput,
    transcription_workflow_id,
)

CAPABILITIES_TTL_SEC = 30.0

# RPC statuses where Temporal guarantees the workflow was never scheduled.
DEFINITIVE_START_REJECTIONS = frozenset(
    {
        RPCStatusCode.INVALID_ARGUMENT,
        RPCStatusCode.UNAUTHENTICATED,
        RPCStatusCode.PERMISSION_DENIED,
        RPCStatusCode.NOT_FOUND,
        RPCStatusCode.FAILED_PRECONDITION,
    }
)


class WorkflowStartRejected(Exception):
    """Temporal definitively refused the start; nothing was scheduled."""


class WorkflowGateway(Protocol):
    async def start_transcription(self, job: TranscriptionInput) -> None: ...

    async def cancel(self, workflow_id: str) -> bool:
        """Request cancellation; False when Temporal does not know the workflow."""
        ...

    async def workflow_status(self, workflow_id: str) -> str | None: ...

    async def check(self) -> None:
        """Raise when Temporal cannot be reached (readiness)."""
        ...


class TemporalGateway:
    def __init__(self, client: Client) -> None:
        self.client = client

    async def start_transcription(self, job: TranscriptionInput) -> None:
        try:
            await self.client.start_workflow(
                TRANSCRIPTION_WORKFLOW,
                job,
                id=transcription_workflow_id(job.job_id),
                task_queue=CPU_TASK_QUEUE,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )
        except RPCError as exc:
            if exc.status in DEFINITIVE_START_REJECTIONS:
                raise WorkflowStartRejected(str(exc)) from exc
            raise

    async def cancel(self, workflow_id: str) -> bool:
        try:
            await self.client.get_workflow_handle(workflow_id).cancel()
        except RPCError as exc:
            if exc.status == RPCStatusCode.NOT_FOUND:
                return False
            raise
        return True

    async def workflow_status(self, workflow_id: str) -> str | None:
        try:
            description = await self.client.get_workflow_handle(workflow_id).describe()
        except RPCError as exc:
            if exc.status == RPCStatusCode.NOT_FOUND:
                return None
            raise
        return description.status.name if description.status is not None else None

    async def check(self) -> None:
        await self.client.service_client.check_health()


class EngineDirectory:
    """Health and live capabilities of installed engines, through their providers."""

    def __init__(
        self,
        provider_factory: Callable[[str], TranscriptionProvider],
        *,
        ttl_sec: float = CAPABILITIES_TTL_SEC,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._factory = provider_factory
        self._providers: dict[str, TranscriptionProvider] = {}
        self._cache: dict[str, tuple[float, EngineDescription]] = {}
        self._ttl = ttl_sec
        self._clock = clock

    def provider(self, engine: str) -> TranscriptionProvider:
        if engine not in self._providers:
            self._providers[engine] = self._factory(engine)
        return self._providers[engine]

    async def health(self, engine: str) -> EngineHealth:
        return await self.provider(engine).health()

    async def describe(self, engine: str) -> EngineDescription | None:
        """Live capabilities, or `None` when the engine cannot answer."""
        cached = self._cache.get(engine)
        if cached is not None and self._clock() - cached[0] < self._ttl:
            return cached[1]
        try:
            description = await self.provider(engine).describe()
        except EngineError:
            self._cache.pop(engine, None)
            return None
        self._cache[engine] = (self._clock(), description)
        return description

    async def status(self, engine: str) -> tuple[EngineHealth, EngineDescription | None]:
        health, description = await asyncio.gather(self.health(engine), self.describe(engine))
        return health, description


@dataclass
class Services:
    jobs: JobRepository
    segments: SegmentRepository
    artifacts: ArtifactRepository
    engine_config: EngineConfigRepository
    store: ArtifactStore
    workflows: WorkflowGateway
    engines: EngineDirectory
    db_engine: AsyncEngine | None = None

    async def check_database(self) -> None:
        if self.db_engine is not None:
            await ping(self.db_engine)


def get_services(request: Request) -> Services:
    services: Services = request.app.state.services
    return services


ServicesDep = Annotated[Services, Depends(get_services)]
