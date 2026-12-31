"""`TranscriptionWorkflow` end to end on a local Temporal dev server.

The real API submits through a real `TemporalGateway`; both workers run in process on
their real task queues with real FFmpeg; inference is the simulated fake engine. This
checks the whole path API -> Temporal -> CPU worker -> STT worker -> engine -> PostgreSQL
model (SQLite here) -> artifacts -> API.

`WorkflowEnvironment.start_local()` downloads the Temporal CLI dev server on first use.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from temporalio.client import WorkflowFailureError
from temporalio.common import RetryPolicy
from temporalio.exceptions import CancelledError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import UnsandboxedWorkflowRunner

from mx_transcription.api import transcriptions as transcriptions_api
from mx_transcription.api.app import create_app
from mx_transcription.api.services import Services, TemporalGateway
from mx_transcription.config import Settings
from mx_transcription.storage.keys import normalized_audio_key
from mx_transcription.workers import workflows
from mx_transcription.workers.cpu_activities import FETCHER_HEADROOM_BYTES
from mx_transcription.workers.cpu_main import build_cpu_worker
from mx_transcription.workers.stt_main import build_stt_worker
from tests.conftest import AUTH, make_settings
from tests.fakes.engine import FakeEngine
from tests.fakes.fetcher import KEY, URL, FakeFetcher, small_wav
from tests.media import requires_ffmpeg, sine
from tests.pipeline import activities

pytestmark = [pytest.mark.temporal, requires_ffmpeg]
BASE = "/api/v1/transcriptions"
MEDIA_URL = "https://media.example.com/clip.wav"
FAST_RETRY = RetryPolicy(
    maximum_attempts=6, initial_interval=timedelta(milliseconds=100), backoff_coefficient=1.0
)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    # A URL-enabled deployment; upload tests are unaffected by the extra settings.
    return make_settings(tmp_path, fetcher_url=URL, fetch_api_key=KEY)


@asynccontextmanager
async def stack(
    settings: Settings,
    services: Services,
    engine: FakeEngine,
    *,
    fetcher: FakeFetcher | None = None,
    sandboxed: bool = True,
    stt_activities: Any = None,
) -> AsyncIterator[tuple[httpx.AsyncClient, WorkflowEnvironment]]:
    async with await WorkflowEnvironment.start_local() as env:
        cpu, stt = activities(services, settings, engine, fetcher)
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


async def submit_url(api: httpx.AsyncClient, url: str = MEDIA_URL) -> str:
    response = await api.post(f"{BASE}/from-url", json={"url": url}, headers=AUTH)
    assert response.status_code == 202, response.text
    return str(response.json()["id"])


async def follow(
    api: httpx.AsyncClient, job_id: str, timeout: float = 60
) -> tuple[Any, list[tuple[str, float]]]:
    """Poll to a terminal status, collecting each observed (stage, progress) change."""
    trace: list[tuple[str, float]] = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = (await api.get(f"{BASE}/{job_id}", headers=AUTH)).json()
        entry = (job["stage"], job["progress"])
        if not trace or trace[-1] != entry:
            trace.append(entry)
        if job["status"] in {"complete", "failed", "cancelled"}:
            return job, trace
        await asyncio.sleep(0.05)
    raise AssertionError(f"job {job_id} stayed {job['status']}")


@pytest.fixture
def mp3(tmp_path: Path) -> bytes:
    return sine(tmp_path / "lecture.mp3", seconds=3.0).read_bytes()


async def queue_without_start(
    api: httpx.AsyncClient,
    services: Services,
    settings: Settings,
    content: bytes,
    *,
    from_url: bool,
) -> tuple[str, Any]:
    original = services.workflows.start_transcription

    async def no_start(job: Any) -> None:
        return None

    services.workflows.start_transcription = no_start  # type: ignore[method-assign]
    try:
        response = (
            await api.post(f"{BASE}/from-url", json={"url": MEDIA_URL}, headers=AUTH)
            if from_url
            else await api.post(
                BASE,
                files={"file": ("lecture.mp3", content, "audio/mpeg")},
                headers=AUTH,
            )
        )
    finally:
        services.workflows.start_transcription = original  # type: ignore[method-assign]
    assert response.status_code == 202, response.text
    job_id = str(response.json()["id"])
    row = await services.jobs.get(job_id)
    assert row is not None
    return job_id, transcriptions_api._workflow_input(row, settings)


async def start_stale_workflow(
    services: Services, env: WorkflowEnvironment, workflow_input: Any
) -> str:
    await services.workflows.start_transcription(workflow_input)
    handle = env.client.get_workflow_handle(f"transcription-{workflow_input.job_id}")
    return await asyncio.wait_for(handle.result(), 30)


def assert_no_media_work(
    services: Services,
    job_id: str,
    fake_engine: FakeEngine,
    fake_fetcher: FakeFetcher,
) -> None:
    assert fake_engine.calls == []
    assert fake_fetcher.calls == []
    assert services.store.local_file(normalized_audio_key(job_id)) is None


async def assert_no_downstream_artifacts(services: Services, job_id: str) -> None:
    assert await services.artifacts.for_job(job_id, kind="audio") == []
    assert await services.artifacts.for_job(job_id, kind="transcript") == []
    assert await services.artifacts.for_job(job_id, kind="engine_result") == []
    assert (await services.segments.page(job_id))[0] == 0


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


@pytest.mark.parametrize("from_url", [False, True], ids=["upload", "url"])
async def test_cancel_while_first_mark_in_flight(
    settings: Settings,
    services: Services,
    fake_engine: FakeEngine,
    mp3: bytes,
    fake_fetcher: FakeFetcher,
    from_url: bool,
) -> None:
    started = slow_mark(services, "downloading" if from_url else "preparing", 2.0)
    async with stack(settings, services, fake_engine, fetcher=fake_fetcher) as (api, _):
        job_id = await submit_url(api) if from_url else await submit(api, mp3)
        await asyncio.wait_for(started.wait(), timeout=60)
        response = await api.post(f"{BASE}/{job_id}/cancel", headers=AUTH)
        assert response.status_code == 202
        job = await wait_for(api, job_id, {"cancelled", "complete", "failed"}, timeout=30)
        assert job["status"] == "cancelled" and job["cancel_requested"] is True
        assert fake_engine.calls == []
        assert fake_fetcher.calls == []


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


async def test_cancel_while_complete_mark_in_flight(
    settings: Settings, services: Services, fake_engine: FakeEngine, mp3: bytes
) -> None:
    started = slow_mark(services, "done", 2.0)
    async with stack(settings, services, fake_engine) as (api, env):
        job_id = await submit(api, mp3)
        await asyncio.wait_for(started.wait(), timeout=60)
        assert (await api.post(f"{BASE}/{job_id}/cancel", headers=AUTH)).status_code == 202
        assert (
            await env.client.get_workflow_handle(f"transcription-{job_id}").result() == "complete"
        )
        job = await wait_for(api, job_id, {"cancelled", "complete", "failed"})
        assert job["status"] == "complete"


# -- URL ingestion ------------------------------------------------------------------------


async def test_url_job_downloads_then_completes(
    settings: Settings, services: Services, fake_engine: FakeEngine, fake_fetcher: FakeFetcher
) -> None:
    fake_fetcher.chunk_delay = 0.15  # stream slowly enough for the polling trace
    async with stack(settings, services, fake_engine, fetcher=fake_fetcher) as (api, env):
        job_id = await submit_url(api)
        job, trace = await follow(api, job_id)
        assert await env.client.get_workflow_handle(f"transcription-{job_id}").result() == (
            "complete"
        )
    assert job["status"] == "complete", job
    assert job["source"]["url"] == MEDIA_URL
    assert job["source"]["filename"] == "clip.wav"
    assert job["source"]["sha256"] == hashlib.sha256(fake_fetcher.media).hexdigest()
    assert job["source"]["size_bytes"] == len(fake_fetcher.media)
    call = fake_fetcher.calls[0]
    assert call["url"] == MEDIA_URL
    # The core writer (at max_upload_bytes) is the authoritative cap, so the fetcher is
    # asked for a little more headroom to keep its post-200 abort from deciding "too large".
    assert call["max_bytes"] == settings.max_upload_bytes + FETCHER_HEADROOM_BYTES
    assert call["max_duration_seconds"] == settings.max_media_duration_sec
    # `downloading` runs first and progress never moves backward (D5).
    stages = [stage for stage, _ in trace]
    assert stages.index("downloading") < stages.index("preparing")
    progresses = [progress for _, progress in trace]
    assert progresses == sorted(progresses)


async def test_download_failure_reports_media_unavailable_without_retry(
    settings: Settings, services: Services, fake_engine: FakeEngine, fake_fetcher: FakeFetcher
) -> None:
    fake_fetcher.code = "unavailable"
    async with stack(settings, services, fake_engine, fetcher=fake_fetcher) as (api, _):
        job = await wait_for(api, await submit_url(api), {"complete", "failed"})
    assert job["status"] == "failed" and job["error"]["code"] == "media_unavailable"
    assert job["stage"] == "downloading"  # the fetch itself failed, not preparation
    assert len(fake_fetcher.calls) == 1  # a definitive refusal is not retried
    assert job["source"]["sha256"] is None and job["source"]["filename"] is None
    assert fake_engine.calls == []


async def test_fetch_outage_is_retried_then_succeeds(
    settings: Settings,
    services: Services,
    fake_engine: FakeEngine,
    fake_fetcher: FakeFetcher,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(workflows, "FETCH_RETRY", FAST_RETRY)
    fake_fetcher.fail_times = 2
    async with stack(settings, services, fake_engine, fetcher=fake_fetcher, sandboxed=False) as (
        api,
        _,
    ):
        job = await wait_for(api, await submit_url(api), {"complete", "failed"})
    assert job["status"] == "complete" and len(fake_fetcher.calls) == 3


async def test_persistent_fetch_outage_fails_after_the_bounded_retries(
    settings: Settings, services: Services, fake_engine: FakeEngine, fake_fetcher: FakeFetcher
) -> None:
    """R9's other half: a fetcher that stays down fails after the production 3 attempts.

    The success-retry test overrides `FETCH_RETRY` to 6 attempts for speed and stops at 2
    failures, so the real 3-attempt bound and the stays-down failure were never exercised.
    """
    fake_fetcher.fail_times = 99  # never comes back within the attempt budget
    async with stack(settings, services, fake_engine, fetcher=fake_fetcher, sandboxed=False) as (
        api,
        _,
    ):
        job = await wait_for(api, await submit_url(api), {"complete", "failed"})
    assert job["status"] == "failed" and job["error"]["code"] == "media_unavailable"
    assert job["stage"] == "downloading"
    assert len(fake_fetcher.calls) == workflows.FETCH_RETRY.maximum_attempts


async def test_oversized_download_fails_job_and_stores_nothing(
    settings: Settings, services: Services, fake_engine: FakeEngine, fake_fetcher: FakeFetcher
) -> None:
    fake_fetcher.media = small_wav() + b"\x00" * (6 * 1024 * 1024)  # over max_upload_bytes
    async with stack(settings, services, fake_engine, fetcher=fake_fetcher) as (api, _):
        job = await wait_for(api, await submit_url(api), {"complete", "failed"})
    assert job["status"] == "failed" and job["error"]["code"] == "media_too_large"
    assert job["stage"] == "downloading" and len(fake_fetcher.calls) == 1
    assert job["source"]["sha256"] is None
    assert list(services.store.staging_dir.iterdir()) == []  # the partial file is gone


async def test_cancel_during_download(
    settings: Settings, services: Services, fake_engine: FakeEngine, fake_fetcher: FakeFetcher
) -> None:
    # Streams under the byte cap at ~4.7 MiB, slowly enough to cancel mid-download.
    fake_fetcher.media = small_wav() + b"\x00" * (70 * 64 * 1024)
    fake_fetcher.chunk_delay = 0.2
    async with stack(settings, services, fake_engine, fetcher=fake_fetcher) as (api, _):
        job_id = await submit_url(api)
        await wait_for(api, job_id, {"running"})
        deadline = time.monotonic() + 30
        while (await api.get(f"{BASE}/{job_id}", headers=AUTH)).json()["stage"] != "downloading":
            if time.monotonic() > deadline:
                raise AssertionError("never reached the downloading stage")
            await asyncio.sleep(0.05)
        assert (await api.post(f"{BASE}/{job_id}/cancel", headers=AUTH)).status_code == 202
        job = await wait_for(api, job_id, {"cancelled", "complete", "failed"}, timeout=30)
    assert job["status"] == "cancelled" and job["cancel_requested"] is True
    assert job["source"]["sha256"] is None  # nothing durable was committed
    stored = await services.jobs.get(job_id)
    assert stored is not None and stored.source_key is None
    assert list(services.store.staging_dir.iterdir()) == []  # the partial file is gone


async def test_cancel_during_source_commit(
    settings: Settings,
    services: Services,
    fake_engine: FakeEngine,
    fake_fetcher: FakeFetcher,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from temporalio import activity as temporal_activity

    committing, cancellation_received = asyncio.Event(), asyncio.Event()
    set_source = services.jobs.set_source

    async def pause_commit(*args: Any, **kwargs: Any) -> bool:
        committing.set()
        while not temporal_activity.is_cancelled():
            await asyncio.sleep(0.05)
        cancellation_received.set()
        return await set_source(*args, **kwargs)

    monkeypatch.setattr(services.jobs, "set_source", pause_commit)
    async with stack(settings, services, fake_engine, fetcher=fake_fetcher) as (api, env):
        job_id = await submit_url(api)
        await asyncio.wait_for(committing.wait(), 15)
        assert (await api.post(f"{BASE}/{job_id}/cancel", headers=AUTH)).status_code == 202
        await asyncio.wait_for(cancellation_received.wait(), 15)
        with pytest.raises(WorkflowFailureError) as cancelled:
            await env.client.get_workflow_handle(f"transcription-{job_id}").result()
        assert isinstance(cancelled.value.cause, CancelledError)
        job = await wait_for(api, job_id, {"cancelled", "complete", "failed"})
    assert job["status"] == "cancelled"
    assert fake_engine.calls == []
    assert job["source"]["sha256"] is None
    assert await services.artifacts.for_job(job_id, kind="source") == []
    assert services.store.source_attempt_objects(job_id) == {}


@pytest.mark.parametrize("from_url", [False, True], ids=["upload", "url"])
async def test_cancellation_between_read_and_workflow_start_stops_before_media(
    settings: Settings,
    services: Services,
    fake_engine: FakeEngine,
    fake_fetcher: FakeFetcher,
    mp3: bytes,
    from_url: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cancelled = asyncio.Event()

    async with stack(settings, services, fake_engine, fetcher=fake_fetcher) as (api, env):
        original_start = services.workflows.start_transcription

        async def cancel_then_start(job: Any) -> None:
            if not cancelled.is_set():
                cancelled.set()
                assert await services.jobs.request_cancel(job.job_id)
            await original_start(job)

        monkeypatch.setattr(services.workflows, "start_transcription", cancel_then_start)
        job_id = await submit_url(api) if from_url else await submit(api, mp3)
        handle = env.client.get_workflow_handle(f"transcription-{job_id}")
        assert await asyncio.wait_for(handle.result(), 30) == "stopped"
        assert cancelled.is_set()
        row = await services.jobs.get(job_id)
        assert row is not None and row.status == "cancelled"
        assert row.cancel_requested is True
        assert_no_media_work(services, job_id, fake_engine, fake_fetcher)
        await assert_no_downstream_artifacts(services, job_id)


@pytest.mark.parametrize("from_url", [False, True], ids=["upload", "url"])
async def test_late_workflow_start_against_cancelled_or_deleted_job_stops_before_media(
    settings: Settings,
    services: Services,
    fake_engine: FakeEngine,
    fake_fetcher: FakeFetcher,
    mp3: bytes,
    from_url: bool,
) -> None:
    async with stack(settings, services, fake_engine, fetcher=fake_fetcher) as (api, env):
        job_id, workflow_input = await queue_without_start(
            api, services, settings, mp3, from_url=from_url
        )
        cancel = await api.post(f"{BASE}/{job_id}/cancel", headers=AUTH)
        assert cancel.status_code == 202 and cancel.json()["status"] == "cancelled"
        assert await start_stale_workflow(services, env, workflow_input) == "stopped"
        row = await services.jobs.get(job_id)
        assert row is not None and row.status == "cancelled"
        assert_no_media_work(services, job_id, fake_engine, fake_fetcher)
        await assert_no_downstream_artifacts(services, job_id)

        deleted_id, deleted_input = await queue_without_start(
            api, services, settings, mp3, from_url=from_url
        )
        assert (await api.post(f"{BASE}/{deleted_id}/cancel", headers=AUTH)).status_code == 202
        assert (await api.delete(f"{BASE}/{deleted_id}", headers=AUTH)).status_code == 204
        assert await start_stale_workflow(services, env, deleted_input) == "stopped"
        assert await services.jobs.get(deleted_id) is None
        assert_no_media_work(services, deleted_id, fake_engine, fake_fetcher)
        await assert_no_downstream_artifacts(services, deleted_id)


@pytest.mark.parametrize("from_url", [False, True], ids=["upload", "url"])
async def test_refused_later_running_mark_stops_before_remaining_work(
    settings: Settings,
    services: Services,
    fake_engine: FakeEngine,
    fake_fetcher: FakeFetcher,
    mp3: bytes,
    from_url: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stage = "preparing" if from_url else "transcribing"
    refused = False

    async with stack(settings, services, fake_engine, fetcher=fake_fetcher) as (api, env):
        original_mark = services.jobs.mark

        async def refuse_later(job_id: str, status: str, **kwargs: Any) -> bool:
            nonlocal refused
            if not refused and status == "running" and kwargs.get("stage") == stage:
                refused = True
                return False
            return await original_mark(job_id, status, **kwargs)

        monkeypatch.setattr(services.jobs, "mark", refuse_later)
        job_id = await submit_url(api) if from_url else await submit(api, mp3)
        handle = env.client.get_workflow_handle(f"transcription-{job_id}")
        assert await asyncio.wait_for(handle.result(), 30) == "stopped"
        row = await services.jobs.get(job_id)
        assert row is not None and row.status == "cancelled"
        assert refused
        assert fake_engine.calls == []
        assert await services.artifacts.for_job(job_id, kind="transcript") == []
        assert (await services.segments.page(job_id))[0] == 0
