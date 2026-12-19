"""REST API end to end in process: auth, submission gate, lifecycle, retrieval and SSE.

Inference is simulated by the fake engine; artifacts come from the real activities
(`tests/pipeline.py`); Temporal is a recording gateway (the real workflow runs in
test_workflow.py).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest

from mx_transcription.api import transcriptions as transcriptions_api
from mx_transcription.api.auth import issue_sse_token
from mx_transcription.api.services import Services, WorkflowStartRejected
from mx_transcription.config import Settings
from mx_transcription.persistence.models import EngineConfig, TranscriptionJob
from mx_transcription.workers.types import transcription_workflow_id
from tests.conftest import (
    ADMIN,
    API_KEY,
    AUTH,
    allow_any_gate,
    drift_default_engine,
    lose_start_ack,
    stub_race_lookups,
)
from tests.fakes.engine import FakeEngine
from tests.fakes.workflows import RecordingGateway
from tests.media import requires_ffmpeg, sine
from tests.pipeline import run_pipeline

BASE = "/api/v1/transcriptions"


@pytest.fixture
def wav(tmp_path: Path) -> bytes:
    return sine(tmp_path / "tone.wav", seconds=2.0).read_bytes()


async def submit(
    api: httpx.AsyncClient,
    content: bytes,
    *,
    filename: str = "talk.wav",
    fields: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    return await api.post(
        BASE,
        data=fields or {},
        files={"file": (filename, content, "audio/wav")},
        headers={**AUTH, **(headers or {})},
    )


def parse_sse(body: str) -> list[tuple[str, Any, str | None]]:
    events: list[tuple[str, Any, str | None]] = []
    for block in body.split("\n\n"):
        lines = [line for line in block.splitlines() if line and not line.startswith(":")]
        fields = dict(line.split(": ", 1) for line in lines if ": " in line)
        if "event" in fields:
            events.append((fields["event"], json.loads(fields["data"]), fields.get("id")))
    return events


# -- System and auth --------------------------------------------------------------------


async def test_health_readiness_version(api: httpx.AsyncClient, gateway: RecordingGateway) -> None:
    assert (await api.get("/healthz")).json()["status"] == "ok"
    ready = await api.get("/readyz")
    assert ready.status_code == 200
    assert ready.json()["checks"] == {"database": "ok", "storage": "ok", "temporal": "ok"}
    gateway.unreachable = True
    not_ready = await api.get("/readyz")
    assert not_ready.status_code == 503 and not_ready.json()["checks"]["temporal"] == "unavailable"
    version = (await api.get("/api/v1/version")).json()
    assert version["api_version"] == "v1" and version["transcript_schema_version"] == "1.0"


async def test_auth_is_required(api: httpx.AsyncClient) -> None:
    for path in (BASE, "/api/v1/engines", "/api/v1/capabilities"):
        assert (await api.get(path)).status_code == 401
        wrong = await api.get(path, headers={"Authorization": "Bearer nope"})
        assert wrong.status_code == 401 and wrong.json()["code"] == "unauthorized"
    assert (await api.get(BASE, headers={"X-API-Key": API_KEY})).status_code == 200
    assert (await api.get(f"{BASE}?api_key={API_KEY}")).status_code == 401


async def test_capabilities(api: httpx.AsyncClient, settings: Settings) -> None:
    body = (await api.get("/api/v1/capabilities", headers=AUTH)).json()
    assert body["default_engine"] == "faster-whisper"
    assert body["artifact_formats"] == ["json", "txt", "srt", "vtt"]
    assert body["upload"]["max_bytes"] == settings.max_upload_bytes


# -- Engines ----------------------------------------------------------------------------


async def test_engine_discovery(api: httpx.AsyncClient, fake_engine: FakeEngine) -> None:
    body = (await api.get("/api/v1/engines", headers=AUTH)).json()
    assert body["default_engine"] == "faster-whisper"
    engine = body["engines"][0]
    assert engine["state"] == "running" and engine["model"] == "fake-whisper-small"
    assert engine["capabilities_source"] == "engine"
    assert engine["capabilities"]["languages"] == ["en", "es", "pt"]
    assert "url" not in json.dumps(body).lower().replace("capabilities", "")

    fake_engine.down = True
    down = (await api.get("/api/v1/engines/faster-whisper", headers=AUTH)).json()
    assert down["state"] == "unavailable" and down["capabilities_source"] == "declared"
    assert "faster-whisper.test" not in json.dumps(down)
    assert (await api.get("/api/v1/engines/nope", headers=AUTH)).status_code == 404


async def test_engine_config_needs_the_admin_key(api: httpx.AsyncClient) -> None:
    patch = {"enabled_engines": ["faster-whisper"], "default_engine": "faster-whisper"}
    forbidden = await api.patch("/api/v1/engines", json=patch, headers=AUTH)
    assert forbidden.status_code == 403 and forbidden.json()["code"] == "forbidden"
    assert (await api.patch("/api/v1/engines", json=patch)).status_code == 401
    ok = await api.patch("/api/v1/engines", json=patch, headers=ADMIN)
    assert ok.status_code == 200
    for bad in ({"enabled_engines": []}, {"default_engine": "nope"}, {"surprise": 1}):
        assert (await api.patch("/api/v1/engines", json=bad, headers=ADMIN)).status_code == 422


# -- Submission -------------------------------------------------------------------------


async def test_submit_accepts_and_starts_the_workflow(
    api: httpx.AsyncClient, gateway: RecordingGateway, services: Services, wav: bytes
) -> None:
    response = await submit(
        api,
        wav,
        fields={
            "language": "es",
            "word_timestamps": "true",
            "formats": "srt,vtt",
            "options": '{"beam_size": 3}',
        },
    )
    assert response.status_code == 202, response.text
    job = response.json()
    assert response.headers["location"] == f"{BASE}/{job['id']}"
    assert (job["status"], job["stage"], job["engine"], job["language"]) == (
        "queued", "queued", "faster-whisper", "es"
    )  # fmt: skip
    assert job["formats"] == ["json", "srt", "vtt"] and job["options"] == {"beam_size": 3}
    assert job["source"]["sha256"] == hashlib.sha256(wav).hexdigest()
    assert job["source"]["size_bytes"] == len(wav)
    started = gateway.started[0]
    assert (started.job_id, started.engine, started.word_timestamps) == (
        job["id"], "faster-whisper", True
    )  # fmt: skip
    stored = await services.jobs.get(job["id"])
    assert stored is not None
    assert await services.store.size(stored.source_key) == len(wav)
    assert list(services.store.staging_dir.iterdir()) == []


@pytest.mark.parametrize(
    ("fields", "status", "code"),
    [
        ({"engine": "whisper.cpp"}, 422, "validation_error"),
        ({"language": "xx"}, 422, "unsupported_capability"),
        ({"language": "english"}, 422, "validation_error"),
        ({"options": '{"best_of": 2}'}, 422, "unsupported_capability"),
        ({"options": "[1]"}, 422, "validation_error"),
        ({"formats": "docx"}, 422, "validation_error"),
        ({"word_timestamps": "maybe"}, 422, "validation_error"),
        ({"diarize": "true"}, 422, "validation_error"),
    ],
)
async def test_submission_validation(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    wav: bytes,
    fields: dict[str, str],
    status: int,
    code: str,
) -> None:
    response = await submit(api, wav, fields=fields)
    assert response.status_code == status and response.json()["code"] == code, response.text
    assert gateway.started == []
    assert (await services.jobs.recent())[0] == 0
    assert list(services.store.staging_dir.iterdir()) == []


async def test_unsupported_word_timestamps(
    api: httpx.AsyncClient, fake_engine: FakeEngine, wav: bytes
) -> None:
    fake_engine.word_timestamps = False
    response = await submit(api, wav, fields={"word_timestamps": "true"})
    assert response.status_code == 422 and response.json()["code"] == "unsupported_capability"


async def test_engine_disabled_and_unavailable(
    api: httpx.AsyncClient, services: Services, fake_engine: FakeEngine, wav: bytes
) -> None:
    fake_engine.down = True
    down = await submit(api, wav)
    assert down.status_code == 503 and down.json()["code"] == "engine_unavailable"
    assert "faster-whisper.test" not in down.text
    fake_engine.down = False
    fake_engine.health_status = 503
    assert (await submit(api, wav)).json()["code"] == "engine_unavailable"

    # The API refuses to disable every engine, so simulate a disabled one in storage.

    async with services.engine_config.sessions() as session:
        row = await session.get(EngineConfig, "runtime")
        assert row is not None
        row.enabled_engines = []
        await session.commit()
    disabled = await submit(api, wav)
    assert disabled.status_code == 409 and disabled.json()["code"] == "engine_disabled"


@pytest.mark.parametrize(
    ("filename", "content", "code"),
    [
        ("talk.exe", b"RIFF\x00\x00\x00\x00WAVEfmt ", "unsupported_media"),
        ("talk.wav", b"<html>not audio at all</html>", "unsupported_media"),
        ("../talk.wav", b"RIFF\x00\x00\x00\x00WAVEfmt ", "unsupported_media"),
    ],
)
async def test_bad_files_are_refused(
    api: httpx.AsyncClient, services: Services, filename: str, content: bytes, code: str
) -> None:
    response = await submit(api, content, filename=filename)
    assert response.status_code == 422 and response.json()["code"] == code
    assert list(services.store.staging_dir.iterdir()) == []


async def test_upload_limits_and_shape(
    api: httpx.AsyncClient, services: Services, settings: Settings
) -> None:
    big = b"RIFF\x00\x00\x00\x00WAVEfmt " + b"\x00" * settings.max_upload_bytes
    too_big = await submit(api, big)
    assert too_big.status_code == 413 and too_big.json()["code"] == "payload_too_large"
    assert list(services.store.staging_dir.iterdir()) == []
    not_multipart = await api.post(
        BASE, content=b"{}", headers={**AUTH, "content-type": "application/json"}
    )
    assert not_multipart.status_code == 422
    no_file = await api.post(BASE, data={"language": "en"}, files={"x": ("", b"")}, headers=AUTH)
    assert no_file.status_code == 422


async def test_fields_after_the_file_are_refused(api: httpx.AsyncClient, wav: bytes) -> None:
    boundary = "b0undary"
    body = (
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\n'
            f"Content-Type: audio/wav\r\n\r\n"
        ).encode()
        + wav
        + (
            f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="language"\r\n\r\nxx\r\n'
            f"--{boundary}--\r\n"
        ).encode()
    )
    response = await api.post(
        BASE,
        content=body,
        headers={**AUTH, "content-type": f"multipart/form-data; boundary={boundary}"},
    )
    assert response.status_code == 422 and "before the file" in response.json()["detail"]


async def test_idempotency(api: httpx.AsyncClient, gateway: RecordingGateway, wav: bytes) -> None:
    headers = {"Idempotency-Key": "retry-me-1"}
    first = await submit(api, wav, fields={"language": "en"}, headers=headers)
    again = await submit(api, wav, fields={"language": "en"}, headers=headers)
    assert first.status_code == 202 and again.status_code == 200
    assert again.headers["idempotent-replayed"] == "true"
    assert again.json()["id"] == first.json()["id"] and len(gateway.started) == 1
    assert len(gateway.start_attempts) == 1
    other = await submit(api, wav, fields={"language": "es"}, headers=headers)
    assert other.status_code == 409 and other.json()["code"] == "idempotency_conflict"
    empty = await submit(api, wav, headers={"Idempotency-Key": " "})
    assert empty.status_code == 422


async def test_replay_while_engine_is_down(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    fake_engine: FakeEngine,
    wav: bytes,
) -> None:
    headers = {"Idempotency-Key": "engine-down-replay"}
    first = await submit(api, wav, headers=headers)
    assert first.status_code == 202, first.text
    fake_engine.down = True
    again = await submit(api, wav, headers=headers)
    assert again.status_code == 200, again.text
    assert again.headers["idempotent-replayed"] == "true"
    assert again.json()["id"] == first.json()["id"]
    assert len(gateway.started) == 1
    assert len(gateway.start_attempts) == 1


async def test_fresh_keyed_submission_is_still_gated(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    fake_engine: FakeEngine,
    wav: bytes,
) -> None:
    headers = {"Idempotency-Key": "fresh-key-gate"}
    fake_engine.down = True
    down = await submit(api, wav, headers=headers)
    assert down.status_code == 503 and down.json()["code"] == "engine_unavailable"
    fake_engine.down = False
    unknown = await submit(api, wav, fields={"engine": "nope"}, headers=headers)
    assert unknown.status_code == 422 and unknown.json()["code"] == "validation_error"
    assert (await services.jobs.recent())[0] == 0
    assert gateway.started == []
    accepted = await submit(api, wav, headers=headers)
    assert accepted.status_code == 202 and len(gateway.started) == 1


async def test_replay_refreshes_job_after_concurrent_cancel(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    wav: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = {"Idempotency-Key": "refresh-cancel"}
    gateway.fail_start = True
    first = await submit(api, wav, headers=headers)
    assert first.status_code == 503
    total, jobs = await services.jobs.recent()
    assert total == 1
    job = jobs[0]
    gateway.fail_start = False
    gateway.started.clear()
    original = transcriptions_api.receive_upload

    async def cancel_during_stream(*args: Any, **kwargs: Any) -> Any:
        upload = await original(*args, **kwargs)
        await services.jobs.mark(job.id, "cancelled", stage="done")
        return upload

    monkeypatch.setattr(transcriptions_api, "receive_upload", cancel_during_stream)
    replay = await submit(api, wav, headers=headers)
    assert replay.status_code == 200
    assert replay.json()["status"] == "cancelled"
    assert gateway.started == []


async def test_replay_of_job_deleted_during_stream_returns_404(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    wav: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = {"Idempotency-Key": "deleted-during-stream"}
    first = await submit(api, wav, headers=headers)
    assert first.status_code == 202
    job_id = first.json()["id"]
    gateway.started.clear()
    original = transcriptions_api.receive_upload

    async def delete_during_stream(*args: Any, **kwargs: Any) -> Any:
        upload = await original(*args, **kwargs)
        await services.jobs.delete(job_id)
        return upload

    monkeypatch.setattr(transcriptions_api, "receive_upload", delete_during_stream)
    replay = await submit(api, wav, headers=headers)
    assert replay.status_code == 404 and replay.json()["code"] == "not_found"
    assert gateway.started == []


async def test_replay_honors_cancel_during_probe(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    wav: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = {"Idempotency-Key": "cancel-during-probe"}
    gateway.fail_start = True
    first = await submit(api, wav, headers=headers)
    assert first.status_code == 503
    total, jobs = await services.jobs.recent()
    assert total == 1
    job = jobs[0]
    gateway.fail_start = False
    gateway.started.clear()

    async def cancel_on_probe(workflow_id: str) -> str | None:
        await services.jobs.mark(job.id, "cancelled", stage="done")
        return None

    monkeypatch.setattr(gateway, "workflow_status", cancel_on_probe)
    replay = await submit(api, wav, headers=headers)
    assert replay.status_code == 200
    assert replay.json()["status"] == "cancelled"
    assert gateway.started == []


async def test_replay_returns_404_when_job_deleted_during_probe(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    wav: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = {"Idempotency-Key": "deleted-during-probe"}
    first = await submit(api, wav, headers=headers)
    assert first.status_code == 202
    job_id = first.json()["id"]
    gateway.started.clear()

    async def delete_on_probe(workflow_id: str) -> str | None:
        await services.jobs.delete(job_id)
        return None

    monkeypatch.setattr(gateway, "workflow_status", delete_on_probe)
    replay = await submit(api, wav, headers=headers)
    assert replay.status_code == 404 and replay.json()["code"] == "not_found"
    assert gateway.started == []


async def test_new_upload_returns_404_when_job_vanishes_before_start(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    wav: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_get = services.jobs.get
    deleted = False

    async def delete_on_get(job_id: str) -> Any:
        nonlocal deleted
        if not deleted:
            deleted = True
            await services.jobs.delete(job_id)
        return await real_get(job_id)

    monkeypatch.setattr(services.jobs, "get", delete_on_get)
    response = await submit(api, wav)
    assert response.status_code == 404 and response.json()["code"] == "not_found"
    assert gateway.started == []


async def test_replay_after_default_engine_change(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    wav: bytes,
) -> None:
    headers = {"Idempotency-Key": "default-drift"}
    first = await submit(api, wav, headers=headers)
    assert first.status_code == 202, first.text
    await drift_default_engine(services)
    replay = await submit(api, wav, headers=headers)
    assert replay.status_code == 200, replay.text
    assert replay.headers["idempotent-replayed"] == "true"
    assert replay.json()["id"] == first.json()["id"]
    assert replay.json()["engine"] == "faster-whisper"
    stored = await services.jobs.get(first.json()["id"])
    assert stored is not None and stored.engine == "faster-whisper"
    other_engine = await submit(api, wav, fields={"engine": "other-engine"}, headers=headers)
    assert other_engine.status_code == 409
    assert other_engine.json()["code"] == "idempotency_conflict"
    other_file = await submit(api, wav + b"\x00", headers=headers)
    assert other_file.status_code == 409
    assert other_file.json()["code"] == "idempotency_conflict"
    assert len(gateway.started) == 1


async def test_upload_recovers_lost_start_acknowledgement(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    wav: bytes,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lose_start_ack(gateway, monkeypatch)
    headers = {"Idempotency-Key": "lost-upload-start"}
    with caplog.at_level(logging.WARNING):
        first = await submit(api, wav, headers=headers)
    assert first.status_code == 202, first.text
    job_id = first.json()["id"]
    row = await services.jobs.get(job_id)
    assert row is not None and row.status == "queued"
    assert await services.store.size(row.source_key) == len(wav)
    assert any(
        f"workflow start failed for job {job_id} but workflow exists" in record.message
        for record in caplog.records
    )
    replay = await submit(api, wav, headers=headers)
    assert replay.status_code == 200 and replay.json()["id"] == job_id
    assert len(gateway.started) == 1
    assert len(gateway.start_attempts) == 1


async def test_uncertain_start_failure_keeps_job(
    api: httpx.AsyncClient, gateway: RecordingGateway, services: Services, wav: bytes
) -> None:
    gateway.fail_start = True
    headers = {"Idempotency-Key": "uncertain-start"}
    response = await submit(api, wav, headers=headers)
    assert response.status_code == 503 and response.json()["code"] == "workflow_unavailable"
    total, jobs = await services.jobs.recent()
    assert total == 1
    row = jobs[0]
    assert response.headers["location"] == f"{BASE}/{row.id}"
    assert row.status == "queued"
    assert await services.store.size(row.source_key) == len(wav)
    gateway.fail_start = False
    replay = await submit(api, wav, headers=headers)
    assert replay.status_code == 200 and replay.json()["id"] == row.id
    assert len(gateway.started) == 1


async def test_unreachable_temporal_keeps_upload_job(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    wav: bytes,
    caplog: pytest.LogCaptureFixture,
) -> None:
    gateway.fail_start = True
    gateway.unreachable = True
    headers = {"Idempotency-Key": "temporal-down-upload"}
    response = await submit(api, wav, headers=headers)
    assert response.status_code == 503 and response.json()["code"] == "workflow_unavailable"
    total, jobs = await services.jobs.recent()
    assert total == 1
    row = jobs[0]
    assert response.headers["location"] == f"{BASE}/{row.id}"
    assert await services.store.size(row.source_key) == len(wav)
    with caplog.at_level(logging.WARNING):
        still_down = await submit(api, wav, headers=headers)
    assert still_down.status_code == 503
    assert still_down.headers["location"] == f"{BASE}/{row.id}"
    assert any(
        f"workflow start unconfirmed for job {row.id}: replay probe failed before start"
        in record.message
        for record in caplog.records
    )
    gateway.fail_start = False
    gateway.unreachable = False
    replay = await submit(api, wav, headers=headers)
    assert replay.status_code == 200 and replay.json()["id"] == row.id
    assert len(gateway.started) == 1


async def test_lost_start_ack_with_failed_probe_keeps_job(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    wav: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = {"Idempotency-Key": "lost-ack-probe-down"}
    lose_start_ack(gateway, monkeypatch)
    gateway.unreachable = True
    response = await submit(api, wav, headers=headers)
    assert response.status_code == 503
    assert response.json()["code"] == "workflow_unavailable"
    total, jobs = await services.jobs.recent()
    assert total == 1
    job = jobs[0]
    assert response.headers["location"] == f"{BASE}/{job.id}"
    assert job.status == "queued"
    assert job.source_key is not None
    assert await services.store.size(job.source_key) == len(wav)
    assert len(gateway.started) == 1
    gateway.unreachable = False
    replay = await submit(api, wav, headers=headers)
    assert replay.status_code == 200 and replay.json()["id"] == job.id
    assert len(gateway.started) == 1


async def test_definitive_rejection_keeps_new_upload(
    api: httpx.AsyncClient, gateway: RecordingGateway, services: Services, wav: bytes
) -> None:
    gateway.reject_start = True
    headers = {"Idempotency-Key": "rejected-key"}
    response = await submit(api, wav, headers=headers)
    assert response.status_code == 503
    assert response.json()["code"] == "workflow_unavailable"
    assert response.json()["detail"] == "could not start the transcription workflow"
    job_id = response.headers["location"].rsplit("/", 1)[-1]
    total, jobs = await services.jobs.recent()
    assert total == 1
    row = jobs[0]
    assert row.id == job_id and row.status == "queued"
    assert row.source_key is not None and await services.store.size(row.source_key) == len(wav)
    assert gateway.started == []
    gateway.reject_start = False
    replay = await submit(api, wav, headers=headers)
    assert replay.status_code == 200, replay.text
    assert replay.headers["idempotent-replayed"] == "true"
    assert replay.json()["id"] == job_id
    assert len(gateway.started) == 1


async def test_definitive_rejection_with_failed_probe_keeps_new_upload(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    wav: bytes,
    caplog: pytest.LogCaptureFixture,
) -> None:
    gateway.reject_start = True
    gateway.unreachable = True
    headers = {"Idempotency-Key": "rejected-probe-down"}
    with caplog.at_level(logging.WARNING):
        response = await submit(api, wav, headers=headers)
    assert response.status_code == 503
    assert response.json()["code"] == "workflow_unavailable"
    assert (
        response.json()["detail"]
        == "workflow start unconfirmed; retry with the same Idempotency-Key"
    )
    assert response.headers["location"].startswith(f"{BASE}/")
    assert any(
        "workflow start unconfirmed for job " in record.message
        and "definitive rejection" in record.message
        and "status probe failed" in record.message
        for record in caplog.records
    )
    total, jobs = await services.jobs.recent()
    assert total == 1
    row = jobs[0]
    assert row.status == "queued"
    assert await services.store.size(row.source_key) == len(wav)
    gateway.reject_start = False
    gateway.unreachable = False
    replay = await submit(api, wav, headers=headers)
    assert replay.status_code == 200
    assert replay.json()["id"] == row.id
    assert len(gateway.started) == 1


async def test_replay_of_failed_kept_job_returns_failed_without_start(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    wav: bytes,
) -> None:
    gateway.fail_start = True
    headers = {"Idempotency-Key": "kept-then-lost"}
    first = await submit(api, wav, headers=headers)
    assert first.status_code == 503
    row = (await services.jobs.recent())[1][0]
    assert await services.jobs.mark(
        row.id,
        "failed",
        stage="done",
        error_code="workflow_lost",
        error_message="workflow never started",
    )
    gateway.fail_start = False
    attempts = len(gateway.start_attempts)
    replay = await submit(api, wav, headers=headers)
    assert replay.status_code == 200, replay.text
    assert replay.json()["id"] == row.id
    assert replay.json()["status"] == "failed"
    assert replay.json()["error"]["code"] == "workflow_lost"
    assert len(gateway.start_attempts) == attempts and gateway.started == []


async def test_replay_probe_failure_refreshes_cancelled_or_deleted_job(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    wav: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = {"Idempotency-Key": "probe-fail-refresh"}
    first = await submit(api, wav, headers=headers)
    assert first.status_code == 202
    cancelled_id = first.json()["id"]

    async def cancel_then_fail(workflow_id: str) -> str | None:
        await services.jobs.mark(cancelled_id, "cancelled", stage="done")
        raise RuntimeError("status probe unavailable")

    monkeypatch.setattr(gateway, "workflow_status", cancel_then_fail)
    replay = await submit(api, wav, headers=headers)
    assert replay.status_code == 200
    assert replay.json()["id"] == cancelled_id and replay.json()["status"] == "cancelled"

    deleted_headers = {"Idempotency-Key": "probe-fail-delete"}
    second = await submit(api, wav, headers=deleted_headers)
    assert second.status_code == 202
    deleted_id = second.json()["id"]

    async def delete_then_fail(workflow_id: str) -> str | None:
        await services.jobs.delete(deleted_id)
        raise RuntimeError("status probe unavailable")

    monkeypatch.setattr(gateway, "workflow_status", delete_then_fail)
    deleted = await submit(api, wav, headers=deleted_headers)
    assert deleted.status_code == 404 and deleted.json()["code"] == "not_found"


async def test_replay_does_not_resolve_engine(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    wav: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = {"Idempotency-Key": "no-resolve-on-replay"}
    first = await submit(api, wav, headers=headers)
    assert first.status_code == 202

    async def forbidden(*args: Any, **kwargs: Any) -> str:
        raise AssertionError("resolve_engine called on a replay")

    monkeypatch.setattr(transcriptions_api, "resolve_engine", forbidden)
    replay = await submit(api, wav, headers=headers)
    assert replay.status_code == 200
    assert replay.json()["id"] == first.json()["id"]
    assert len(gateway.start_attempts) == 1


async def test_replay_of_cancel_requested_queued_job_does_not_start(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    wav: bytes,
) -> None:
    headers = {"Idempotency-Key": "cancel-requested-replay"}
    first = await submit(api, wav, headers=headers)
    assert first.status_code == 202
    job_id = first.json()["id"]
    assert await services.jobs.request_cancel(job_id)
    attempts = len(gateway.start_attempts)
    replay = await submit(api, wav, headers=headers)
    assert replay.status_code == 200 and replay.json()["id"] == job_id
    assert len(gateway.start_attempts) == attempts
    row = await services.jobs.get(job_id)
    assert row is not None and row.status == "queued" and row.cancel_requested is True


async def test_replay_start_failure_with_workflow_present_returns_200(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    wav: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = {"Idempotency-Key": "replay-probe-found"}
    first = await submit(api, wav, headers=headers)
    assert first.status_code == 202
    job_id = first.json()["id"]
    gateway.statuses.pop(transcription_workflow_id(job_id))
    gateway.started.clear()
    gateway.start_attempts.clear()

    async def land_then_reject(job: Any) -> None:
        gateway.start_attempts.append(job)
        gateway.started.append(job)
        gateway.statuses[transcription_workflow_id(job.job_id)] = "RUNNING"
        raise WorkflowStartRejected("already exists")

    monkeypatch.setattr(gateway, "start_transcription", land_then_reject)
    replay = await submit(api, wav, headers=headers)
    assert replay.status_code == 200
    assert replay.headers["idempotent-replayed"] == "true"
    assert replay.json()["id"] == job_id
    assert len(gateway.started) == 1
    row = await services.jobs.get(job_id)
    assert row is not None and row.source_key is not None


async def test_recording_gateway_rejects_duplicate_workflow(
    api: httpx.AsyncClient, gateway: RecordingGateway, wav: bytes
) -> None:
    first = await submit(api, wav)
    assert first.status_code == 202
    with pytest.raises(RuntimeError):
        await gateway.start_transcription(gateway.started[0])


async def test_failed_start_replay_returns_404_when_job_deleted_during_probe(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    wav: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = {"Idempotency-Key": "deleted-during-failed-start"}
    first = await submit(api, wav, headers=headers)
    assert first.status_code == 202
    job_id = first.json()["id"]
    gateway.statuses.pop(transcription_workflow_id(job_id))

    async def delete_then_reject(job: Any) -> None:
        await services.jobs.delete(job.job_id)
        raise WorkflowStartRejected("definitively rejected")

    monkeypatch.setattr(gateway, "start_transcription", delete_then_reject)
    replay = await submit(api, wav, headers=headers)
    assert replay.status_code == 404
    assert replay.json()["code"] == "not_found"


async def test_replay_failed_start_returns_refreshed_terminal_job(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    wav: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = {"Idempotency-Key": "cancelled-during-failed-start"}
    first = await submit(api, wav, headers=headers)
    assert first.status_code == 202
    job_id = first.json()["id"]
    gateway.statuses.pop(transcription_workflow_id(job_id))

    async def cancel_then_fail(job: Any) -> None:
        await services.jobs.request_cancel(job.job_id)
        assert await services.jobs.mark(job.job_id, "cancelled", stage="done")
        raise RuntimeError("temporal unavailable")

    monkeypatch.setattr(gateway, "start_transcription", cancel_then_fail)
    replay = await submit(api, wav, headers=headers)
    assert replay.status_code == 200
    assert replay.json()["id"] == job_id
    assert replay.json()["status"] == "cancelled"
    assert replay.json()["cancel_requested"] is True


async def test_concurrent_new_upload_and_keyed_replay_keep_job_and_single_workflow(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    wav: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = {"Idempotency-Key": "competing-starts"}
    entered = asyncio.Event()
    replay_started = asyncio.Event()
    start_calls = 0

    async def competing_start(job: Any) -> None:
        nonlocal start_calls
        start_calls += 1
        if start_calls == 1:
            entered.set()
            await asyncio.wait_for(replay_started.wait(), 5)
            raise WorkflowStartRejected("definitively rejected")
        gateway.started.append(job)
        gateway.statuses[transcription_workflow_id(job.job_id)] = "RUNNING"
        replay_started.set()

    monkeypatch.setattr(gateway, "start_transcription", competing_start)
    original_task = asyncio.create_task(submit(api, wav, headers=headers))
    await asyncio.wait_for(entered.wait(), 5)
    replay = await submit(api, wav, headers=headers)
    original = await original_task
    assert replay.status_code == 200, replay.text
    assert original.status_code == 202, original.text
    job_id = replay.json()["id"]
    assert original.json()["id"] == job_id
    assert start_calls == 2 and [job.job_id for job in gateway.started] == [job_id]
    row = await services.jobs.get(job_id)
    assert row is not None and row.status == "queued"
    assert row.source_key is not None and await services.store.size(row.source_key) == len(wav)
    assert (await services.jobs.recent())[0] == 1


async def test_replay_start_after_other_attempt_observes_absence_keeps_job(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    wav: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = {"Idempotency-Key": "absence-then-replay"}
    probe_entered = asyncio.Event()
    replay_started = asyncio.Event()
    start_calls = 0
    status_calls = 0

    async def competing_start(job: Any) -> None:
        nonlocal start_calls
        start_calls += 1
        if start_calls == 1:
            raise WorkflowStartRejected("definitively rejected")
        gateway.started.append(job)
        gateway.statuses[transcription_workflow_id(job.job_id)] = "RUNNING"
        replay_started.set()

    async def delayed_status(workflow_id: str) -> str | None:
        nonlocal status_calls
        status_calls += 1
        if status_calls == 1:
            probe_entered.set()
            await asyncio.wait_for(replay_started.wait(), 5)
            return None
        return gateway.statuses.get(workflow_id)

    monkeypatch.setattr(gateway, "start_transcription", competing_start)
    monkeypatch.setattr(gateway, "workflow_status", delayed_status)
    original_task = asyncio.create_task(submit(api, wav, headers=headers))
    await asyncio.wait_for(probe_entered.wait(), 5)
    replay = await submit(api, wav, headers=headers)
    original = await original_task
    assert replay.status_code == 200, replay.text
    assert original.status_code == 503, original.text
    assert original.json()["code"] == "workflow_unavailable"
    job_id = replay.json()["id"]
    assert original.headers["location"] == f"{BASE}/{job_id}"
    assert start_calls == 2 and [job.job_id for job in gateway.started] == [job_id]
    row = await services.jobs.get(job_id)
    assert row is not None and row.status == "queued"
    assert row.source_key is not None and await services.store.size(row.source_key) == len(wav)
    assert (await services.jobs.recent())[0] == 1


async def test_definitive_rejection_with_workflow_present_returns_202(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    wav: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def reject_after_landing(job):
        gateway.statuses[transcription_workflow_id(job.job_id)] = "RUNNING"
        raise WorkflowStartRejected("already exists")

    monkeypatch.setattr(gateway, "start_transcription", reject_after_landing)
    response = await submit(api, wav)
    assert response.status_code == 202, response.text
    job = response.json()
    row = await services.jobs.get(job["id"])
    assert row is not None and row.status == "queued"
    assert row.source_key is not None and await services.store.size(row.source_key) == len(wav)
    assert response.headers["location"] == f"{BASE}/{job['id']}"


async def test_replay_under_definitive_rejection_keeps_job(
    api: httpx.AsyncClient, gateway: RecordingGateway, services: Services, wav: bytes
) -> None:
    headers = {"Idempotency-Key": "replay-rejected"}
    first = await submit(api, wav, headers=headers)
    assert first.status_code == 202
    job_id = first.json()["id"]
    gateway.statuses.pop(transcription_workflow_id(job_id))
    gateway.reject_start = True
    replay = await submit(api, wav, headers=headers)
    assert replay.status_code == 503
    assert replay.json()["code"] == "workflow_unavailable"
    assert replay.headers["location"] == f"{BASE}/{job_id}"
    row = await services.jobs.get(job_id)
    assert row is not None and row.status == "queued"
    assert row.source_key is not None and await services.store.size(row.source_key) == len(wav)
    assert len(gateway.started) == 1


async def test_start_failure_warnings_name_classification_and_job(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    wav: bytes,
    caplog: pytest.LogCaptureFixture,
) -> None:
    gateway.fail_start = True
    with caplog.at_level(logging.WARNING):
        response = await submit(api, wav)
    assert response.status_code == 503
    assert (
        response.json()["detail"]
        == "workflow start unconfirmed; retry with the same Idempotency-Key"
    )
    total, jobs = await services.jobs.recent()
    assert total == 1
    assert any(f"unconfirmed for job {jobs[0].id}" in record.message for record in caplog.records)
    caplog.clear()
    gateway.fail_start = False
    gateway.reject_start = True
    with caplog.at_level(logging.WARNING):
        rejected = await submit(api, wav)
    assert rejected.status_code == 503
    assert any("definitively rejected for job " in record.message for record in caplog.records)


async def test_replay_starts_missing_workflow(
    api: httpx.AsyncClient, gateway: RecordingGateway, services: Services, wav: bytes
) -> None:
    headers = {"Idempotency-Key": "missing-workflow"}
    fields = {
        "language": "es",
        "word_timestamps": "true",
        "formats": "srt",
        "options": '{"beam_size": 3}',
    }
    first = await submit(api, wav, fields=fields, headers=headers)
    assert first.status_code == 202
    job_id = first.json()["id"]
    async with services.jobs.sessions() as session:
        row = await session.get(TranscriptionJob, job_id)
        assert row is not None
        row.language = "pt"
        row.options = {"beam_size": 5}
        row.formats = ["json", "txt"]
        await session.commit()
    gateway.statuses.pop(transcription_workflow_id(job_id))
    replay = await submit(api, wav, fields=fields, headers=headers)
    assert replay.status_code == 200 and replay.json()["id"] == job_id
    assert [job.job_id for job in gateway.started] == [job_id, job_id]
    restarted = gateway.started[-1]
    assert (
        restarted.job_id,
        restarted.engine,
        restarted.language,
        restarted.word_timestamps,
        restarted.source_url,
    ) == (job_id, "faster-whisper", "pt", True, None)
    assert restarted.options == {"beam_size": 5}
    assert restarted.formats == ["json", "txt"]


async def test_race_path_confirms_the_winner_s_job(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    wav: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = {"Idempotency-Key": "race-key"}
    first = await submit(api, wav, headers=headers)
    assert first.status_code == 202
    job_id = first.json()["id"]
    gateway.statuses.pop(transcription_workflow_id(job_id))
    gateway.started.clear()
    await drift_default_engine(services)

    stub_race_lookups(services, monkeypatch)
    monkeypatch.setattr(transcriptions_api, "gate_submission", allow_any_gate)
    loser = await submit(api, wav, headers=headers)
    assert loser.status_code == 200, loser.text
    assert loser.headers["idempotent-replayed"] == "true"
    assert loser.json()["id"] == job_id
    assert loser.json()["engine"] == "faster-whisper"
    stored = await services.jobs.get(job_id)
    assert stored is not None and stored.engine == "faster-whisper"
    assert [job.job_id for job in gateway.started] == [job_id]


async def test_race_path_does_not_restart_running_workflow(
    api: httpx.AsyncClient,
    gateway: RecordingGateway,
    services: Services,
    wav: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = {"Idempotency-Key": "race-running-key"}
    first = await submit(api, wav, headers=headers)
    assert first.status_code == 202
    job_id = first.json()["id"]
    gateway.started.clear()
    stub_race_lookups(services, monkeypatch)
    loser = await submit(api, wav, headers=headers)
    assert loser.status_code == 200, loser.text
    assert loser.json()["id"] == job_id
    assert gateway.started == []
    assert len(gateway.start_attempts) == 1


# -- Lifecycle --------------------------------------------------------------------------


async def test_list_get_cancel_delete(
    api: httpx.AsyncClient, gateway: RecordingGateway, services: Services, wav: bytes
) -> None:
    ids = [(await submit(api, wav)).json()["id"] for _ in range(3)]
    listing = (await api.get(f"{BASE}?limit=2", headers=AUTH)).json()
    assert listing["total"] == 3 and [j["id"] for j in listing["items"]] == ids[::-1][:2]
    assert (await api.get(f"{BASE}?status=complete", headers=AUTH)).json()["total"] == 0

    job = (await api.get(f"{BASE}/{ids[0]}", headers=AUTH)).json()
    assert (
        job["links"]["events"] == f"{BASE}/{ids[0]}/events" and job["links"]["transcript"] is None
    )
    assert (await api.get(f"{BASE}/{'0' * 32}", headers=AUTH)).status_code == 404
    assert (await api.get(f"{BASE}/not-an-id", headers=AUTH)).status_code == 422

    active = await api.delete(f"{BASE}/{ids[0]}", headers=AUTH)
    assert active.status_code == 409 and active.json()["code"] == "job_active"

    cancelled = await api.post(f"{BASE}/{ids[0]}/cancel", headers=AUTH)
    assert cancelled.status_code == 202 and cancelled.json()["cancel_requested"] is True
    assert gateway.cancelled == [transcription_workflow_id(ids[0])]

    # A workflow Temporal never heard of: the job is cancelled directly.
    gateway.statuses.pop(transcription_workflow_id(ids[1]))
    lost = (await api.post(f"{BASE}/{ids[1]}/cancel", headers=AUTH)).json()
    assert lost["status"] == "cancelled"
    again = await api.post(f"{BASE}/{ids[1]}/cancel", headers=AUTH)
    assert again.status_code == 409 and again.json()["code"] == "job_terminal"

    deleted = await api.delete(f"{BASE}/{ids[1]}", headers=AUTH)
    assert deleted.status_code == 204
    assert (await api.get(f"{BASE}/{ids[1]}", headers=AUTH)).status_code == 404
    assert not (services.store.root / "jobs" / ids[1]).exists()

    gateway.unreachable = True
    down = await api.post(f"{BASE}/{ids[2]}/cancel", headers=AUTH)
    assert down.status_code == 503 and down.json()["code"] == "workflow_unavailable"


async def test_results_are_409_until_complete(api: httpx.AsyncClient, wav: bytes) -> None:
    job_id = (await submit(api, wav)).json()["id"]
    for suffix in ("transcript", "segments", "artifacts", "artifacts/srt"):
        response = await api.get(f"{BASE}/{job_id}/{suffix}", headers=AUTH)
        assert response.status_code == 409 and response.json()["code"] == "not_complete"


@requires_ffmpeg
async def test_completed_job_artifacts_and_segments(
    api: httpx.AsyncClient,
    services: Services,
    settings: Settings,
    fake_engine: FakeEngine,
    wav: bytes,
) -> None:
    job_id = (await submit(api, wav, fields={"word_timestamps": "true", "formats": "srt"})).json()[
        "id"
    ]
    await run_pipeline(services, settings, fake_engine, job_id)

    job = (await api.get(f"{BASE}/{job_id}", headers=AUTH)).json()
    assert job["status"] == "complete" and job["progress"] == 1.0
    assert job["source"]["duration_seconds"] == pytest.approx(2.0, abs=0.1)
    assert job["result"]["segment_count"] == 2 and job["result"]["model"] == "fake-whisper-small"
    assert job["result"]["language"] == "en" and job["result"]["language_source"] == "detected"
    assert job["links"]["transcript"] == f"{BASE}/{job_id}/transcript"

    transcript = await api.get(f"{BASE}/{job_id}/transcript", headers=AUTH)
    assert transcript.headers["content-type"].startswith("application/json")
    body = transcript.json()
    assert body["schema_version"] == "1.0" and body["transcription_id"] == job_id
    assert body["text"] == "Hello world. Second line."
    assert body["engine"] == {
        "name": "faster-whisper", "provider": "http-stt-v1", "model": "fake-whisper-small",
        "model_version": "rev1",
    }  # fmt: skip
    assert body["source"]["sha256"] == hashlib.sha256(wav).hexdigest()
    assert (
        body["audio"]["sample_rate"] == 16000 and body["features"]["word_timestamps"] == "present"
    )

    artifacts = (await api.get(f"{BASE}/{job_id}/artifacts", headers=AUTH)).json()
    assert [a["format"] for a in artifacts] == ["json", "srt"]
    srt = await api.get(f"{BASE}/{job_id}/artifacts/srt", headers=AUTH)
    assert srt.text.startswith("1\n00:00:00,000 --> 00:00:01,200\nHello world.\n")
    assert srt.headers["etag"] == f'"{hashlib.sha256(srt.content).hexdigest()}"'
    assert 'filename="talk.srt"' in srt.headers["content-disposition"]
    srt_meta = next(a for a in artifacts if a["format"] == "srt")
    assert srt_meta["size_bytes"] == len(srt.content)
    partial = await api.get(
        f"{BASE}/{job_id}/artifacts/srt", headers={**AUTH, "Range": "bytes=0-1"}
    )
    assert partial.status_code == 206 and partial.content == b"1\n"
    missing = await api.get(f"{BASE}/{job_id}/artifacts/vtt", headers=AUTH)
    assert missing.status_code == 404
    assert (await api.get(f"{BASE}/{job_id}/artifacts/docx", headers=AUTH)).status_code == 422

    page = (await api.get(f"{BASE}/{job_id}/segments?limit=1", headers=AUTH)).json()
    assert page["total"] == 2 and page["next_offset"] == 1
    assert (
        page["items"][0]["id"] == "seg-000001" and page["items"][0]["words"][0]["text"] == "Hello"
    )
    ranged = (
        await api.get(
            f"{BASE}/{job_id}/segments?start_seconds=1.25&include_words=false", headers=AUTH
        )
    ).json()
    assert [s["text"] for s in ranged["items"]] == ["Second line."] and ranged["items"][0][
        "words"
    ] is None
    bad = await api.get(f"{BASE}/{job_id}/segments?start_seconds=5&end_seconds=1", headers=AUTH)
    assert bad.status_code == 422

    assert (await api.delete(f"{BASE}/{job_id}", headers=AUTH)).status_code == 204
    assert not (services.store.root / "jobs" / job_id).exists()


# -- SSE --------------------------------------------------------------------------------


async def test_sse_snapshot_updates_and_close(
    api: httpx.AsyncClient, services: Services, wav: bytes
) -> None:
    job_id = (await submit(api, wav)).json()["id"]

    async def drive() -> None:
        await asyncio.sleep(0.2)
        await services.jobs.mark(job_id, "running", stage="transcribing", progress=0.5)
        await asyncio.sleep(1.5)
        await services.jobs.mark(job_id, "failed", error_code="engine_rejected", error_message="no")

    driver = asyncio.create_task(drive())
    response = await api.get(f"{BASE}/{job_id}/events", headers=AUTH)
    await driver
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.text.startswith("retry: 3000")
    frames = parse_sse(response.text)
    names = [name for name, _, _ in frames]
    assert names[0] == "snapshot" and names[-1] == "update"
    assert frames[0][1]["status"] == "queued" and frames[0][2] == "0"
    assert [f[1]["status"] for f in frames] == ["queued", "running", "failed"]
    assert frames[1][1]["progress"] == 0.5 and frames[1][1]["stage"] == "transcribing"
    assert frames[-1][1]["status"] == "failed"
    assert frames[-1][1]["error"] == {"code": "engine_rejected", "message": "no"}
    assert [int(f[2]) for f in frames if f[2]] == sorted(int(f[2]) for f in frames if f[2])


async def test_sse_on_terminal_and_deleted_jobs(
    api: httpx.AsyncClient, services: Services, wav: bytes
) -> None:
    job_id = (await submit(api, wav)).json()["id"]
    await services.jobs.mark(job_id, "cancelled", stage="done")
    frames = parse_sse((await api.get(f"{BASE}/{job_id}/events", headers=AUTH)).text)
    assert [f[0] for f in frames] == ["snapshot"] and frames[0][1]["status"] == "cancelled"
    assert (await api.get(f"{BASE}/{'0' * 32}/events", headers=AUTH)).status_code == 404


async def test_sse_token_for_browsers(
    api: httpx.AsyncClient, services: Services, wav: bytes
) -> None:
    job_id = (await submit(api, wav)).json()["id"]
    await services.jobs.mark(job_id, "cancelled", stage="done")
    issued = await api.post("/api/v1/auth/sse-token", json={"resource_id": job_id}, headers=AUTH)
    token = issued.json()["token"]
    assert (await api.get(f"{BASE}/{job_id}/events?sse_token={token}")).status_code == 200
    other = issue_sse_token([API_KEY], "transcription", "f" * 32)
    assert (await api.get(f"{BASE}/{job_id}/events?sse_token={other}")).status_code == 401
    expired = issue_sse_token([API_KEY], "transcription", job_id, now=0)
    assert (await api.get(f"{BASE}/{job_id}/events?sse_token={expired}")).status_code == 401
    assert (await api.get(f"{BASE}/{job_id}?sse_token={token}")).status_code == 401
