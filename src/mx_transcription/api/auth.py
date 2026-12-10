"""Service API keys, an admin key for engine configuration, and short-lived SSE tokens.

Protected routes accept `Authorization: Bearer <key>` or `X-API-Key: <key>`, compared in
constant time against every configured key (`API_KEY` is comma-separated so keys can
rotate). Engine configuration (`PATCH /api/v1/engines`) needs a key from
`ADMIN_API_KEY`; with no admin key configured it is refused, unless
`ALLOW_UNAUTHENTICATED=true` (local development).

This is a trusted-deployment model: every holder of a service key sees and can cancel
every job. It provides no per-user resource isolation. `submitted_by` on a job records a
short hash of the key that submitted it, for auditing only.

Browsers cannot set headers on `EventSource`, so an authenticated client first calls
`POST /api/v1/auth/sse-token` and passes the result as `?sse_token=`. Tokens name one
job, expire after 60 seconds, and are HMAC-SHA256 signed with the first service key.
Long-lived keys are never accepted in a query string.

Adapted from mx-tts-engine `api/auth.py` (9374bcb): the admin key is new.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Awaitable, Callable
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from mx_transcription.api.errors import ApiError, ErrorCode, error_responses
from mx_transcription.config import Settings

SSE_TOKEN_TTL_SEC = 60
API_KEY_HEADER = "X-API-Key"
SseResourceType = Literal["transcription"]

# Signs SSE tokens when no key is configured (ALLOW_UNAUTHENTICATED=true).
_DEV_SIGNING_KEY = secrets.token_urlsafe(32)


def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


SettingsDep = Annotated[Settings, Depends(get_settings)]


def presented_key(request: Request) -> str | None:
    authorization = request.headers.get("authorization", "")
    scheme, _, credentials = authorization.partition(" ")
    if scheme.lower() == "bearer" and credentials.strip():
        return credentials.strip()
    header_key = request.headers.get(API_KEY_HEADER)
    return header_key.strip() if header_key else None


def _matches_any(candidate: str, keys: list[str]) -> bool:
    matched = False
    for key in keys:  # no early exit, so timing does not reveal which key matched
        matched |= hmac.compare_digest(candidate.encode(), key.encode())
    return matched


def key_fingerprint(key: str | None) -> str | None:
    """A short, non-reversible label for the key that made a request."""
    return hashlib.sha256(key.encode()).hexdigest()[:12] if key else None


def _unauthorized(detail: str = "missing or invalid API key") -> ApiError:
    return ApiError(ErrorCode.UNAUTHORIZED, detail, {"WWW-Authenticate": "Bearer"})


def has_valid_api_key(request: Request, settings: Settings) -> bool:
    if settings.allow_unauthenticated:
        return True
    key = presented_key(request)
    return key is not None and _matches_any(key, settings.api_keys + settings.admin_api_keys)


async def require_api_key(request: Request, settings: SettingsDep) -> None:
    if not has_valid_api_key(request, settings):
        raise _unauthorized()


async def require_admin_key(request: Request, settings: SettingsDep) -> None:
    key = presented_key(request)
    if settings.admin_api_keys:
        if key is not None and _matches_any(key, settings.admin_api_keys):
            return
        if key is None or not _matches_any(key, settings.api_keys):
            raise _unauthorized()
        raise ApiError(ErrorCode.FORBIDDEN, "this operation needs an admin API key")
    if settings.allow_unauthenticated:
        return
    if key is None or not _matches_any(key, settings.api_keys):
        raise _unauthorized()
    raise ApiError(ErrorCode.FORBIDDEN, "admin operations are disabled; set ADMIN_API_KEY")


def _signing_keys(settings: Settings) -> list[str]:
    return settings.api_keys or [_DEV_SIGNING_KEY]


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _b64decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(key: str, payload_b64: str) -> str:
    return _b64encode(hmac.new(key.encode(), f"v1.{payload_b64}".encode(), hashlib.sha256).digest())


def issue_sse_token(
    keys: list[str], resource_type: str, resource_id: str, *, now: float | None = None
) -> str:
    issued = time.time() if now is None else now
    payload = {"t": resource_type, "r": resource_id, "e": int(issued) + SSE_TOKEN_TTL_SEC}
    payload_b64 = _b64encode(json.dumps(payload, separators=(",", ":")).encode())
    return f"v1.{payload_b64}.{_sign(keys[0], payload_b64)}"


def verify_sse_token(
    token: str, keys: list[str], resource_type: str, resource_id: str, *, now: float | None = None
) -> bool:
    version, _, rest = token.partition(".")
    payload_b64, _, signature = rest.partition(".")
    if version != "v1" or not payload_b64 or not signature:
        return False
    signed = False
    for key in keys:
        signed |= hmac.compare_digest(_sign(key, payload_b64), signature)
    if not signed:
        return False
    try:
        payload = json.loads(_b64decode(payload_b64))
        expires, kind, rid = int(payload["e"]), str(payload["t"]), str(payload["r"])
    except (ValueError, KeyError, TypeError, binascii.Error):
        return False
    current = time.time() if now is None else now
    return current < expires and kind == resource_type and rid == resource_id


def require_stream_auth(
    resource_type: SseResourceType, id_param: str
) -> Callable[..., Awaitable[None]]:
    async def dependency(request: Request, settings: SettingsDep) -> None:
        if has_valid_api_key(request, settings):
            return
        token = request.query_params.get("sse_token")
        resource_id = request.path_params.get(id_param, "")
        if token and verify_sse_token(token, _signing_keys(settings), resource_type, resource_id):
            return
        raise _unauthorized("missing or invalid API key or sse_token")

    return dependency


class SseTokenRequest(BaseModel):
    resource_type: SseResourceType = "transcription"
    resource_id: str = Field(min_length=1, max_length=64)


class SseTokenResponse(BaseModel):
    token: str
    expires_in: int = Field(description="Seconds until the token expires.")


router = APIRouter(
    prefix="/api/v1/auth", tags=["auth"], responses=error_responses(ErrorCode.UNAUTHORIZED)
)


@router.post(
    "/sse-token",
    response_model=SseTokenResponse,
    dependencies=[Depends(require_api_key)],
    summary="Issue a 60-second token for one job's event stream",
    description=(
        "Browsers cannot send headers with `EventSource`. Pass the token as `?sse_token=` "
        "on `/api/v1/transcriptions/{id}/events`; request a fresh one on every reconnect."
    ),
)
async def create_sse_token(body: SseTokenRequest, settings: SettingsDep) -> SseTokenResponse:
    token = issue_sse_token(_signing_keys(settings), body.resource_type, body.resource_id)
    return SseTokenResponse(token=token, expires_in=SSE_TOKEN_TTL_SEC)
