"""`/api/v1/engines`: discovery, health and runtime selection of transcription engines.

`engine_config` holds which installed engines are enabled and which is the default;
engine URLs and credentials come only from the environment and are never returned.
`GET` probes each enabled engine's `/health` and `/v1/capabilities` on every call and
never contacts a disabled engine. `PATCH` (admin key) edits the enabled list and default
atomically and refuses a result that would leave the default disabled.

The submission gate used by `POST /api/v1/transcriptions`: 422 for an unknown engine or
an unsupported language, option or capability; 409 for a disabled engine; 503 when the
engine is unreachable. Work never moves to another engine.

Adapted from mx-tts-engine `api/engines.py` (9374bcb).
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from mx_transcription.api.auth import require_admin_key, require_api_key
from mx_transcription.api.errors import ApiError, ErrorCode, error_responses, not_found
from mx_transcription.api.services import Services, ServicesDep
from mx_transcription.persistence.repositories import EngineConfigConflict, EngineConfigRecord
from mx_transcription.transcription.capabilities import (
    EngineCapabilities,
    UnknownEngineError,
    UnsupportedCapabilityError,
    check_request,
    installed_engine,
    installed_engines,
)

EngineState = Literal["disabled", "running", "unavailable"]

router = APIRouter(
    prefix="/api/v1/engines",
    tags=["engines"],
    dependencies=[Depends(require_api_key)],
    responses=error_responses(ErrorCode.UNAUTHORIZED),
)


class EngineOut(BaseModel):
    name: str
    provider: str = Field(description="Provider contract the engine speaks.")
    description: str
    enabled: bool
    default: bool
    state: EngineState = Field(
        description="`disabled` (installed, not enabled), `running` (enabled and healthy) "
        "or `unavailable` (enabled, health check failing)."
    )
    health_error: str | None = None
    model: str | None = Field(default=None, description="Model the running engine serves.")
    model_version: str | None = None
    capabilities: EngineCapabilities
    capabilities_source: Literal["engine", "declared"] = Field(
        description="`engine`: reported live by the running engine for its model. "
        "`declared`: the provider's maximum, shown while the engine cannot answer."
    )


class EnginesOut(BaseModel):
    default_engine: str
    enabled_engines: list[str]
    engines: list[EngineOut]


class EnginesPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled_engines: list[str] | None = Field(
        default=None, description="Replaces the enabled list. Names must be installed."
    )
    default_engine: str | None = Field(
        default=None, description="Must be enabled once the patch is applied."
    )


async def engine_out(services: Services, config: EngineConfigRecord, name: str) -> EngineOut:
    row = installed_engine(name)
    enabled = name in config.enabled_engines
    state: EngineState = "disabled"
    health_error = None
    description = None
    if enabled:
        health, description = await services.engines.status(name)
        state = "running" if health.ok else "unavailable"
        health_error = health.detail
    return EngineOut(
        name=name,
        provider=row.provider,
        description=row.description,
        enabled=enabled,
        default=name == config.default_engine,
        state=state,
        health_error=health_error,
        model=description.model if description else None,
        model_version=description.model_version if description else None,
        capabilities=description.capabilities if description else row.declared,
        capabilities_source="engine" if description else "declared",
    )


async def _engines_out(services: Services, config: EngineConfigRecord) -> EnginesOut:
    engines = await asyncio.gather(
        *(engine_out(services, config, name) for name in installed_engines())
    )
    return EnginesOut(
        default_engine=config.default_engine,
        enabled_engines=config.enabled_engines,
        engines=list(engines),
    )


async def resolve_engine(services: Services, requested: str | None) -> str:
    if requested:
        return requested
    return (await services.engine_config.require()).default_engine


async def gate_submission(
    services: Services,
    engine: str,
    *,
    language: str | None,
    word_timestamps: bool,
    options: Mapping[str, Any],
) -> EngineCapabilities:
    """Refuse work the engine cannot do now; return its live capabilities."""
    try:
        installed_engine(engine)
    except UnknownEngineError as exc:
        raise ApiError(ErrorCode.VALIDATION_ERROR, str(exc)) from exc
    config = await services.engine_config.require()
    if engine not in config.enabled_engines:
        raise ApiError(
            ErrorCode.ENGINE_DISABLED,
            f"engine {engine!r} is disabled; enabled: {', '.join(config.enabled_engines)}",
        )
    health = await services.engines.health(engine)
    description = await services.engines.describe(engine) if health.ok else None
    if description is None:
        raise ApiError(
            ErrorCode.ENGINE_UNAVAILABLE,
            f"engine {engine!r} is unavailable: {health.detail or 'capabilities unavailable'}",
        )
    try:
        check_request(
            engine,
            description.capabilities,
            language=language,
            word_timestamps=word_timestamps,
            options=options,
        )
    except UnsupportedCapabilityError as exc:
        raise ApiError(ErrorCode.UNSUPPORTED_CAPABILITY, str(exc)) from exc
    return description.capabilities


def _apply_patch(patch: EnginesPatch, current: EngineConfigRecord) -> tuple[list[str], str]:
    installed = set(installed_engines())
    named = [*(patch.enabled_engines or [])]
    if patch.default_engine is not None:
        named.append(patch.default_engine)
    unknown = sorted({name for name in named if name not in installed})
    if unknown:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            f"unknown engine(s) {unknown}; installed: {', '.join(sorted(installed))}",
        )
    enabled = (
        list(dict.fromkeys(patch.enabled_engines))
        if patch.enabled_engines is not None
        else current.enabled_engines
    )
    if not enabled:
        raise ApiError(ErrorCode.VALIDATION_ERROR, "at least one engine must stay enabled")
    default = patch.default_engine if patch.default_engine is not None else current.default_engine
    if default not in enabled:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            f"default engine {default!r} would be disabled; enable it or name another default",
        )
    return enabled, default


@router.get("", response_model=EnginesOut, summary="List installed engines with live state")
async def list_engines(services: ServicesDep) -> EnginesOut:
    return await _engines_out(services, await services.engine_config.require())


@router.get(
    "/{name}",
    response_model=EngineOut,
    summary="One engine's state, model and capabilities",
    responses=error_responses(ErrorCode.NOT_FOUND),
)
async def get_engine(name: str, services: ServicesDep) -> EngineOut:
    if name not in installed_engines():
        raise not_found(f"engine {name!r}")
    return await engine_out(services, await services.engine_config.require(), name)


@router.patch(
    "",
    response_model=EnginesOut,
    summary="Enable or disable engines and choose the default (admin key)",
    dependencies=[Depends(require_admin_key)],
    responses=error_responses(
        ErrorCode.FORBIDDEN, ErrorCode.CONFIG_CONFLICT, ErrorCode.VALIDATION_ERROR
    ),
)
async def patch_engines(patch: EnginesPatch, services: ServicesDep) -> EnginesOut:
    try:
        config = await services.engine_config.update(lambda cur: _apply_patch(patch, cur))
    except EngineConfigConflict as exc:
        raise ApiError(ErrorCode.CONFIG_CONFLICT, str(exc)) from exc
    return await _engines_out(services, config)
