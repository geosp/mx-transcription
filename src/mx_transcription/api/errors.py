"""Stable error envelopes: `{"detail": "...", "code": "..."}`.

Clients branch on `code`, never on `detail`. Pydantic request-validation errors keep
FastAPI's own 422 body (`detail` is a list) and have no `code`.

Adapted from mx-tts-engine `api/errors.py` (9374bcb) with transcription codes.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from mx_transcription.storage.files import UnsafePathError


class ErrorCode(StrEnum):
    UNAUTHORIZED = "unauthorized"
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"
    PAYLOAD_TOO_LARGE = "payload_too_large"
    VALIDATION_ERROR = "validation_error"
    UNSUPPORTED_MEDIA = "unsupported_media"
    UNSUPPORTED_CAPABILITY = "unsupported_capability"
    ENGINE_DISABLED = "engine_disabled"
    NOT_COMPLETE = "not_complete"
    JOB_TERMINAL = "job_terminal"
    JOB_ACTIVE = "job_active"
    IDEMPOTENCY_CONFLICT = "idempotency_conflict"
    CONFIG_CONFLICT = "config_conflict"
    INGESTION_DISABLED = "ingestion_disabled"
    ENGINE_UNAVAILABLE = "engine_unavailable"
    WORKFLOW_UNAVAILABLE = "workflow_unavailable"
    NOT_READY = "not_ready"


ERROR_STATUS: dict[ErrorCode, int] = {
    ErrorCode.UNAUTHORIZED: status.HTTP_401_UNAUTHORIZED,
    ErrorCode.FORBIDDEN: status.HTTP_403_FORBIDDEN,
    ErrorCode.NOT_FOUND: status.HTTP_404_NOT_FOUND,
    ErrorCode.PAYLOAD_TOO_LARGE: status.HTTP_413_CONTENT_TOO_LARGE,
    ErrorCode.VALIDATION_ERROR: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ErrorCode.UNSUPPORTED_MEDIA: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ErrorCode.UNSUPPORTED_CAPABILITY: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ErrorCode.ENGINE_DISABLED: status.HTTP_409_CONFLICT,
    ErrorCode.NOT_COMPLETE: status.HTTP_409_CONFLICT,
    ErrorCode.JOB_TERMINAL: status.HTTP_409_CONFLICT,
    ErrorCode.JOB_ACTIVE: status.HTTP_409_CONFLICT,
    ErrorCode.IDEMPOTENCY_CONFLICT: status.HTTP_409_CONFLICT,
    ErrorCode.CONFIG_CONFLICT: status.HTTP_409_CONFLICT,
    ErrorCode.INGESTION_DISABLED: status.HTTP_409_CONFLICT,
    ErrorCode.ENGINE_UNAVAILABLE: status.HTTP_503_SERVICE_UNAVAILABLE,
    ErrorCode.WORKFLOW_UNAVAILABLE: status.HTTP_503_SERVICE_UNAVAILABLE,
    ErrorCode.NOT_READY: status.HTTP_503_SERVICE_UNAVAILABLE,
}


class ErrorResponse(BaseModel):
    detail: str
    code: ErrorCode


class ApiError(Exception):
    def __init__(self, code: ErrorCode, detail: str, headers: dict[str, str] | None = None) -> None:
        self.code = code
        self.status_code = ERROR_STATUS[code]
        self.detail = detail
        self.headers = headers
        super().__init__(detail)


def not_found(what: str) -> ApiError:
    return ApiError(ErrorCode.NOT_FOUND, f"{what} not found")


def error_responses(*codes: ErrorCode) -> dict[int | str, dict[str, Any]]:
    """OpenAPI response declarations for the given error codes."""
    responses: dict[int | str, dict[str, Any]] = {}
    for code in codes:
        code_status = ERROR_STATUS[code]
        label = code.value.replace("_", " ").capitalize()
        entry = responses.get(code_status)
        if entry is not None:
            entry["description"] = f"{entry['description']}; {label}"
            continue
        response: dict[str, Any] = {"description": label, "model": ErrorResponse}
        if code_status == status.HTTP_422_UNPROCESSABLE_CONTENT:
            response.pop("model")
            response["content"] = {
                "application/json": {
                    "schema": {
                        "anyOf": [
                            {"$ref": "#/components/schemas/ErrorResponse"},
                            {"$ref": "#/components/schemas/HTTPValidationError"},
                        ]
                    }
                }
            }
        responses[code_status] = response
    return responses


async def _api_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApiError)
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail, "code": exc.code.value},
        headers=exc.headers,
    )


async def _unsafe_path(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"detail": "invalid identifier", "code": ErrorCode.VALIDATION_ERROR.value},
    )


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, _api_error)
    app.add_exception_handler(UnsafePathError, _unsafe_path)
