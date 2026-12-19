"""`POST /from-url`: URL validation, 202 shape, idempotency and the disabled refusal.

The fetch itself is exercised by the workflow and activity tests; here the URL never
leaves the process. The module's `settings` fixture configures a fetcher, as a URL-
enabled deployment would; the disabled variants build a second app over the same
services with the flag off.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

from mx_transcription.api import transcriptions as transcriptions_api
from mx_transcription.api.app import create_app
from mx_transcription.api.services import Services
from mx_transcription.config import Settings
from tests.conftest import (
    AUTH,
    allow_any_gate,
    drift_default_engine,
    lose_start_ack,
    make_settings,
    stub_race_lookups,
)
from tests.fakes.fetcher import KEY, URL
from tests.fakes.workflows import RecordingGateway

BASE = "/api/v1/transcriptions"
MEDIA_URL = "https://media.example.com/talk.mp3"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path, fetcher_url=URL, fetch_api_key=KEY)


@asynccontextmanager
async def client_with(settings: Settings, services: Services) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(settings, services=services)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as client:
            yield client


async def submit_url(
    api: httpx.AsyncClient,
    url: Any = MEDIA_URL,
    *,
    fields: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    return await api.post(
        f"{BASE}/from-url",
        json={"url": url, **(fields or {})},
        headers={**AUTH, **(headers or {})},
    )


# -- Acceptance -------------------------------------------------------------------------


async def test_from_url_accepts_and_defers_the_source(
    api: httpx.AsyncClient, gateway: RecordingGateway, settings: Settings
) -> None:
    response = await submit_url(
        api, fields={"language": "es", "options": {"beam_size": 3}, "formats": ["srt"]}
    )
    assert response.status_code == 202, response.text
    job = response.json()
    assert response.headers["location"] == f"{BASE}/{job['id']}"
    assert (job["status"], job["stage"], job["engine"], job["language"]) == (
        "queued", "queued", "faster-whisper", "es"
    )  # fmt: skip
    assert job["formats"] == ["json", "srt"] and job["options"] == {"beam_size": 3}
    # The media arrives later, through the workflow's fetch_media step.
    assert job["source"]["url"] == MEDIA_URL
    assert job["source"]["filename"] is None
    assert job["source"]["content_type"] is None
    assert job["source"]["size_bytes"] is None
    assert job["source"]["sha256"] is None
    assert job["links"]["transcript"] is None
    started = gateway.started[0]
    assert started.source_url == MEDIA_URL
    assert started.fetch_wall_timeout_sec == settings.fetch_timeout_sec


async def test_from_url_requires_auth(api: httpx.AsyncClient) -> None:
    unauth = await api.post(f"{BASE}/from-url", json={"url": MEDIA_URL})
    assert unauth.status_code == 401 and unauth.json()["code"] == "unauthorized"


async def test_from_url_preserves_reservation_when_temporal_is_down(
    api: httpx.AsyncClient, gateway: RecordingGateway, services: Services
) -> None:
    gateway.fail_start = True
    headers = {"Idempotency-Key": "paused-start"}
    response = await submit_url(api, headers=headers)
    assert response.status_code == 503 and response.json()["code"] == "workflow_unavailable"
    still_down = await submit_url(api, headers=headers)
    assert (
        still_down.status_code == 503
        and still_down.headers["location"] == response.headers["location"]
    )
    gateway.fail_start = False
    replay = await submit_url(api, headers=headers)
    assert replay.status_code == 200 and replay.headers["location"] == response.headers["location"]
    assert len(gateway.started) == 1


async def test_url_replay_under_definitive_rejection_keeps_job(
    api: httpx.AsyncClient, gateway: RecordingGateway, services: Services
) -> None:
    headers = {"Idempotency-Key": "replay-rejected-url"}
    first = await submit_url(api, headers=headers)
    assert first.status_code == 202
    job_id = first.json()["id"]
    gateway.statuses.pop(f"transcription-{job_id}")
    gateway.reject_start = True
    replay = await submit_url(api, headers=headers)
    assert replay.status_code == 503
    assert replay.json()["code"] == "workflow_unavailable"
    assert replay.headers["location"] == f"{BASE}/{job_id}"
    row = await services.jobs.get(job_id)
    assert row is not None and row.status == "queued"
    assert len(gateway.started) == 1


# -- Validation (R13: refused URLs create no job) ---------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/a.mp3",
        "https://user:pw@example.com/a.mp3",
        "https://pw@example.com@a.mp3",  # userinfo before the (refused) host
        "http://127.0.0.1/a.mp3",
        "http://10.1.2.3/a.mp3",
        "http://192.168.1.9:8080/a.mp3",
        "http://[::1]/a.mp3",
        "http://169.254.169.254/latest/meta-data",
        "http://100.64.5.6/a.mp3",
        "http://224.0.0.5/a.mp3",
        "https://example.com:99999/a",
        "not-a-url",
        "",
        "https://example.com/" + "x" * 2100,
    ],
)
async def test_refused_urls_create_no_job(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    url: str,
) -> None:
    response = await submit_url(api, url)
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "validation_error"
    assert gateway.started == []
    assert (await api.get(BASE, headers=AUTH)).json()["total"] == 0


async def test_gates_engines_and_fields_like_the_upload_path(
    api: httpx.AsyncClient, gateway: RecordingGateway
) -> None:
    bad = [
        ({"engine": "whisper.cpp"}, 422, "validation_error"),
        ({"language": "xx"}, 422, "unsupported_capability"),
        ({"options": {"best_of": 2}}, 422, "unsupported_capability"),
        ({"formats": ["docx"]}, 422, "validation_error"),
    ]
    for fields, status, code in bad:
        response = await submit_url(api, fields=fields)
        assert response.status_code == status, (fields, response.text)
        assert response.json()["code"] == code, (fields, response.text)
    surprise = await api.post(
        f"{BASE}/from-url", json={"url": MEDIA_URL, "surprise": 1}, headers=AUTH
    )
    assert surprise.status_code == 422  # pydantic body schema rejects unknown keys
    assert gateway.started == []


# -- Idempotency (R3, R12) --------------------------------------------------------------


async def test_replays_same_request_and_conflicts_on_different(
    api: httpx.AsyncClient, gateway: RecordingGateway
) -> None:
    key = {"Idempotency-Key": "url-key"}
    first = await submit_url(api, headers=key)
    assert first.status_code == 202
    replay = await submit_url(api, headers=key)
    assert replay.status_code == 200, replay.text
    assert replay.headers["idempotent-replayed"] == "true"
    assert replay.json()["id"] == first.json()["id"]
    assert len(gateway.started) == 1

    conflict = await submit_url(api, "https://other.example.com/b.mp3", headers=key)
    assert conflict.status_code == 409 and conflict.json()["code"] == "idempotency_conflict"

    other_key = await submit_url(api, headers={"Idempotency-Key": "url-key-2"})
    assert other_key.status_code == 202  # same URL, fresh key: a new job


async def test_fingerprint_follows_the_normalized_url(api: httpx.AsyncClient) -> None:
    key = {"Idempotency-Key": "normalized"}
    first = await submit_url(api, "https://Media.Example.COM:8443/A.MP3?token=1#frag", headers=key)
    assert first.status_code == 202
    same = await submit_url(api, "https://media.example.com:8443/A.MP3?token=1#other", headers=key)
    assert same.status_code == 200 and same.json()["id"] == first.json()["id"]
    # The query selects the media: a different query is a different request.
    query = await submit_url(api, "https://media.example.com:8443/A.MP3?token=2", headers=key)
    assert query.status_code == 409


async def test_url_replay_after_default_engine_change(
    api: httpx.AsyncClient, gateway: RecordingGateway, services: Services
) -> None:
    key = {"Idempotency-Key": "url-default-drift"}
    first = await submit_url(api, headers=key)
    assert first.status_code == 202
    await drift_default_engine(services)
    replay = await submit_url(api, headers=key)
    assert replay.status_code == 200, replay.text
    assert replay.headers["idempotent-replayed"] == "true"
    assert replay.json()["id"] == first.json()["id"]
    conflict = await submit_url(api, fields={"engine": "other-engine"}, headers=key)
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "idempotency_conflict"


async def test_url_race_path_confirms_winner_after_default_engine_change(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = {"Idempotency-Key": "url-race-drift"}
    first = await submit_url(api, headers=key)
    assert first.status_code == 202
    job_id = first.json()["id"]
    gateway.statuses.pop(f"transcription-{job_id}")
    gateway.started.clear()
    await drift_default_engine(services)

    monkeypatch.setattr(transcriptions_api, "gate_submission", allow_any_gate)
    stub_race_lookups(services, monkeypatch)
    loser = await submit_url(api, headers=key)
    assert loser.status_code == 200, loser.text
    assert loser.json()["id"] == job_id
    assert [job.job_id for job in gateway.started] == [job_id]


# -- Feature flag (R15, R11) ------------------------------------------------------------


async def test_capabilities_report_url_ingestion(
    api: httpx.AsyncClient, settings: Settings
) -> None:
    body = (await api.get("/api/v1/capabilities", headers=AUTH)).json()
    assert body["url_ingestion"] == {
        "enabled": True,
        "max_bytes": settings.max_upload_bytes,
        "max_duration_seconds": settings.max_media_duration_sec,
    }


@pytest.mark.parametrize(
    "overrides",
    [
        {"fetcher_url": ""},  # no fetcher configured: disabled by default (D7)
        {"url_ingestion_enabled": False},  # explicit off wins over a configured fetcher
    ],
)
async def test_disabled_deployment_refuses_url_submission(
    settings: Settings, services: Services, overrides: dict[str, Any]
) -> None:
    async with client_with(settings.model_copy(update=overrides), services) as api:
        response = await submit_url(api)
        assert response.status_code == 409 and response.json()["code"] == "ingestion_disabled"
        body = (await api.get("/api/v1/capabilities", headers=AUTH)).json()
        assert body["url_ingestion"]["enabled"] is False


async def test_url_submission_recovers_lost_start_acknowledgement(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lose_start_ack(gateway, monkeypatch)
    headers = {"Idempotency-Key": "lost-start-ack"}
    first = await submit_url(api, headers=headers)
    replay = await submit_url(api, headers=headers)
    assert first.status_code == 202
    assert replay.status_code == 200
    assert replay.json()["id"] == first.json()["id"]
    assert len(gateway.started) == 1
