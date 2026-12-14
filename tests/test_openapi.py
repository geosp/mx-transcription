"""The committed docs/openapi.json must match the implemented API exactly."""

from __future__ import annotations

import json
from pathlib import Path

from mx_transcription.api.openapi import build_openapi, render_openapi

COMMITTED = Path(__file__).resolve().parents[1] / "docs" / "openapi.json"


def test_committed_contract_matches_the_code() -> None:
    assert COMMITTED.read_text(encoding="utf-8") == render_openapi(), (
        "docs/openapi.json is stale; run: uv run python -m mx_transcription.api.openapi"
    )


def test_contract_covers_the_baseline_operations() -> None:
    paths = build_openapi()["paths"]
    expected = {
        ("/healthz", "get"), ("/readyz", "get"), ("/api/v1/version", "get"),
        ("/api/v1/capabilities", "get"), ("/api/v1/auth/sse-token", "post"),
        ("/api/v1/engines", "get"), ("/api/v1/engines", "patch"),
        ("/api/v1/engines/{name}", "get"),
        ("/api/v1/transcriptions", "post"), ("/api/v1/transcriptions", "get"),
        ("/api/v1/transcriptions/from-url", "post"),
        ("/api/v1/transcriptions/{job_id}", "get"),
        ("/api/v1/transcriptions/{job_id}", "delete"),
        ("/api/v1/transcriptions/{job_id}/cancel", "post"),
        ("/api/v1/transcriptions/{job_id}/events", "get"),
        ("/api/v1/transcriptions/{job_id}/transcript", "get"),
        ("/api/v1/transcriptions/{job_id}/segments", "get"),
        ("/api/v1/transcriptions/{job_id}/artifacts", "get"),
        ("/api/v1/transcriptions/{job_id}/artifacts/{fmt}", "get"),
    }  # fmt: skip
    actual = {(path, method) for path, ops in paths.items() for method in ops}
    assert actual == expected
    upload = paths["/api/v1/transcriptions"]["post"]["requestBody"]["content"]
    assert "file" in upload["multipart/form-data"]["schema"]["properties"]
    assert json.dumps(build_openapi()).count("#/components/schemas/ErrorResponse") > 10
