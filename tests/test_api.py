"""REST API end to end in process: auth, submission gate, lifecycle, retrieval and SSE.

Inference is simulated by the fake engine; artifacts come from the real activities
(`tests/pipeline.py`); Temporal is a recording gateway (the real workflow runs in
test_workflow.py).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from mx_transcription.api.auth import issue_sse_token
from mx_transcription.api.services import Services
from mx_transcription.config import Settings
from mx_transcription.persistence.models import EngineConfig
from tests.conftest import ADMIN, API_KEY, AUTH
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
    other = await submit(api, wav, fields={"language": "es"}, headers=headers)
    assert other.status_code == 409 and other.json()["code"] == "idempotency_conflict"
    empty = await submit(api, wav, headers={"Idempotency-Key": " "})
    assert empty.status_code == 422


async def test_workflow_start_failure_rolls_back(
    api: httpx.AsyncClient, gateway: RecordingGateway, services: Services, wav: bytes
) -> None:
    gateway.fail_start = True
    response = await submit(api, wav)
    assert response.status_code == 503 and response.json()["code"] == "workflow_unavailable"
    assert (await services.jobs.recent())[0] == 0
    assert not any(p.is_file() for p in services.store.root.rglob("*") if ".staging" not in p.parts)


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
    assert gateway.cancelled == [f"transcription-{ids[0]}"]

    # A workflow Temporal never heard of: the job is cancelled directly.
    gateway.statuses.pop(f"transcription-{ids[1]}")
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
