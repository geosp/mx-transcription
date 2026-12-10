"""`TranscriptionWorkflow` end to end on a local Temporal dev server.

The real API submits through a real `TemporalGateway`; both workers run in process on
their real task queues with real FFmpeg; inference is the simulated fake engine. This
checks the whole path API -> Temporal -> CPU worker -> STT worker -> engine -> PostgreSQL
model (SQLite here) -> artifacts -> API.

`WorkflowEnvironment.start_local()` downloads the Temporal CLI dev server on first use.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from temporalio.common import RetryPolicy
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import UnsandboxedWorkflowRunner

from mx_transcription.api.app import create_app
from mx_transcription.api.services import Services, TemporalGateway
from mx_transcription.config import Settings
from mx_transcription.workers import workflows
from mx_transcription.workers.cpu_main import build_cpu_worker
from mx_transcription.workers.stt_main import build_stt_worker
from tests.conftest import AUTH
from tests.fakes.engine import FakeEngine
from tests.media import requires_ffmpeg, sine
from tests.pipeline import activities

pytestmark = [pytest.mark.temporal, requires_ffmpeg]
BASE = "/api/v1/transcriptions"
FAST_RETRY = RetryPolicy(
    maximum_attempts=6, initial_interval=timedelta(milliseconds=100), backoff_coefficient=1.0
)


@asynccontextmanager
async def stack(
    settings: Settings,
    services: Services,
    engine: FakeEngine,
    *,
    sandboxed: bool = True,
    stt_activities: Any = None,
) -> AsyncIterator[tuple[httpx.AsyncClient, WorkflowEnvironment]]:
    async with await WorkflowEnvironment.start_local() as env:
        cpu, stt = activities(services, settings, engine)
        options: dict[str, Any] = (
            {} if sandboxed else {"workflow_runner": UnsandboxedWorkflowRunner()}
        )
        cpu_worker = build_cpu_worker(env.client, cpu, **options)
        stt_worker = build_stt_worker(env.client, stt_activities or stt, max_concurrent=2)
        services.workflows = TemporalGateway(env.client)
        app = create_app(settings, services=services)
        async with cpu_worker, stt_worker, app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as api:
                yield api, env


async def wait_for(
    api: httpx.AsyncClient, job_id: str, statuses: set[str], timeout: float = 60
) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = (await api.get(f"{BASE}/{job_id}", headers=AUTH)).json()
        if job["status"] in statuses:
            return job
        await asyncio.sleep(0.2)
    raise AssertionError(f"job {job_id} stayed {job['status']}")


async def submit(api: httpx.AsyncClient, content: bytes, **fields: str) -> str:
    response = await api.post(
        BASE, data=fields, files={"file": ("lecture.mp3", content, "audio/mpeg")}, headers=AUTH
    )
    assert response.status_code == 202, response.text
    return str(response.json()["id"])


@pytest.fixture
def mp3(tmp_path: Path) -> bytes:
    return sine(tmp_path / "lecture.mp3", seconds=3.0).read_bytes()


async def test_complete_transcription(
    settings: Settings, services: Services, fake_engine: FakeEngine, mp3: bytes
) -> None:
    async with stack(settings, services, fake_engine) as (api, env):
        job_id = await submit(api, mp3, word_timestamps="true", language="en")
        job = await wait_for(api, job_id, {"complete", "failed"})
        assert job["status"] == "complete", job
        handle = env.client.get_workflow_handle(f"transcription-{job_id}")
        assert await handle.result() == "complete"

        assert job["stage"] == "done" and job["progress"] == 1.0
        assert job["result"]["segment_count"] == 2 and job["result"]["language"] == "en"
        assert job["source"]["duration_seconds"] == pytest.approx(3.0, abs=0.15)
        call = fake_engine.calls[0]
        assert call.fields["language"] == ["en"] and call.fields["stream"] == ["true"]
        artifacts = (await api.get(f"{BASE}/{job_id}/artifacts", headers=AUTH)).json()
        assert [a["format"] for a in artifacts] == ["json", "srt", "txt", "vtt"]
        vtt = (await api.get(f"{BASE}/{job_id}/artifacts/vtt", headers=AUTH)).text
        assert vtt.startswith("WEBVTT\n\nseg-000001\n00:00:00.000 --> 00:00:01.200\nHello world.")
        segments = (await api.get(f"{BASE}/{job_id}/segments", headers=AUTH)).json()
        assert segments["total"] == 2 and segments["items"][1]["words"][0]["text"] == "Second"
        # Payloads stayed small: no transcript text or audio in workflow history.
        history = await handle.fetch_history()
        assert "Hello world" not in history.to_json()


async def test_invalid_media_fails_without_inference(
    settings: Settings, services: Services, fake_engine: FakeEngine
) -> None:
    async with stack(settings, services, fake_engine) as (api, _):
        bogus = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\x00" * 2048
        job_id = await submit(api, bogus)
        job = await wait_for(api, job_id, {"complete", "failed"})
    assert job["status"] == "failed" and job["error"]["code"] == "media_invalid"
    assert job["stage"] == "preparing" and fake_engine.calls == []


async def test_engine_rejection_is_not_retried(
    settings: Settings, services: Services, fake_engine: FakeEngine, mp3: bytes
) -> None:
    fake_engine.reject_status = 422
    async with stack(settings, services, fake_engine) as (api, _):
        job = await wait_for(api, await submit(api, mp3), {"complete", "failed"})
    assert job["status"] == "failed" and job["error"]["code"] == "engine_rejected"
    assert "decoded" in job["error"]["message"] and len(fake_engine.calls) == 1


async def test_engine_outage_is_retried_then_succeeds(
    settings: Settings,
    services: Services,
    fake_engine: FakeEngine,
    mp3: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(workflows, "TRANSCRIBE_RETRY", FAST_RETRY)
    # Health and capabilities stay fine, so the submission gate accepts the job; the
    # transcription endpoint then answers 503 twice.
    fake_engine.fail_times = 2
    async with stack(settings, services, fake_engine, sandboxed=False) as (api, _):
        job = await wait_for(api, await submit(api, mp3), {"complete", "failed"})
    assert job["status"] == "complete" and len(fake_engine.calls) == 3


async def test_retry_reuses_the_stored_engine_result(
    settings: Settings,
    services: Services,
    fake_engine: FakeEngine,
    mp3: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A transcription attempt that dies after saving its result never repeats inference."""
    monkeypatch.setattr(workflows, "TRANSCRIBE_RETRY", FAST_RETRY)
    _, stt = activities(services, settings, fake_engine)
    original = stt.artifacts.put
    failures = {"left": 1}

    async def flaky_put(*args: Any, **kwargs: Any) -> None:
        if kwargs.get("kind") == "engine_result" and failures["left"]:
            failures["left"] -= 1
            raise RuntimeError("database connection lost")
        await original(*args, **kwargs)

    monkeypatch.setattr(stt.artifacts, "put", flaky_put)
    async with stack(settings, services, fake_engine, sandboxed=False, stt_activities=stt) as (
        api,
        _,
    ):
        job = await wait_for(api, await submit(api, mp3), {"complete", "failed"})
    assert job["status"] == "complete" and failures["left"] == 0
    assert len(fake_engine.calls) == 1


async def test_cancel_during_transcription(
    settings: Settings, services: Services, fake_engine: FakeEngine, mp3: bytes
) -> None:
    fake_engine.delay = 30.0
    async with stack(settings, services, fake_engine) as (api, env):
        job_id = await submit(api, mp3)
        await wait_for(api, job_id, {"running"})
        deadline = time.monotonic() + 30
        while not fake_engine.received and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
        response = await api.post(f"{BASE}/{job_id}/cancel", headers=AUTH)
        assert response.status_code == 202
        started = time.monotonic()
        job = await wait_for(api, job_id, {"cancelled", "complete", "failed"}, timeout=20)
        assert job["status"] == "cancelled" and job["cancel_requested"] is True
        assert time.monotonic() - started < 10
        description = await env.client.get_workflow_handle(f"transcription-{job_id}").describe()
        assert description.status is not None and description.status.name == "CANCELED"
        assert (await api.get(f"{BASE}/{job_id}/transcript", headers=AUTH)).status_code == 409
    assert fake_engine.calls == []  # the engine request was abandoned mid-flight


def slow_mark(services: Services, stage: str, seconds: float) -> asyncio.Event:
    """Delay the first status mark that reaches `stage`, and signal when it starts.

    Lets a test cancel exactly while that mark's activity is in flight, so the
    cancellation lands on the workflow while it awaits the status write.
    """
    started = asyncio.Event()
    original = services.jobs.mark
    fired = False

    async def hooked(job_id: str, status: Any, **kwargs: Any) -> bool:
        nonlocal fired
        if not fired and kwargs.get("stage") == stage:
            fired = True
            started.set()
            await asyncio.sleep(seconds)
        return await original(job_id, status, **kwargs)

    services.jobs.mark = hooked  # type: ignore[method-assign]
    return started


async def test_cancel_while_first_mark_in_flight(
    settings: Settings, services: Services, fake_engine: FakeEngine, mp3: bytes
) -> None:
    started = slow_mark(services, "preparing", 2.0)
    async with stack(settings, services, fake_engine) as (api, _):
        job_id = await submit(api, mp3)
        await asyncio.wait_for(started.wait(), timeout=60)
        response = await api.post(f"{BASE}/{job_id}/cancel", headers=AUTH)
        assert response.status_code == 202
        job = await wait_for(api, job_id, {"cancelled", "complete", "failed"}, timeout=30)
        assert job["status"] == "cancelled" and job["cancel_requested"] is True
        assert fake_engine.calls == []  # the queued job never moved on past the mark


async def test_cancel_between_steps(
    settings: Settings, services: Services, fake_engine: FakeEngine, mp3: bytes
) -> None:
    started = slow_mark(services, "transcribing", 2.0)
    async with stack(settings, services, fake_engine) as (api, _):
        job_id = await submit(api, mp3)
        await asyncio.wait_for(started.wait(), timeout=60)
        response = await api.post(f"{BASE}/{job_id}/cancel", headers=AUTH)
        assert response.status_code == 202
        job = await wait_for(api, job_id, {"cancelled", "complete", "failed"}, timeout=30)
        assert job["status"] == "cancelled" and job["cancel_requested"] is True
        assert fake_engine.calls == []  # inference never started on the way out
