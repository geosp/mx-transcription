"""The fetch client and the `fetch_media` activity, against the fake fetcher service.

The client speaks the fetcher HTTP contract over an injected async transport; the activity
runs in an `ActivityEnvironment` so its storage writes, cap enforcement, error typing
and staging cleanup are checked without Temporal or a network.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

from mx_transcription.api.services import Services
from mx_transcription.config import Settings
from mx_transcription.domain.jobs import stage_progress
from mx_transcription.storage.files import reserve_temp_path
from mx_transcription.storage.keys import source_object_key
from mx_transcription.workers.cpu_activities import CpuActivities
from mx_transcription.workers.fetch_client import FetchClient, FetchFailure
from mx_transcription.workers.types import (
    FetchMediaInput,
    FinalizeTranscriptInput,
    MarkJobInput,
    PrepareMediaInput,
)
from tests.fakes.engine import FakeEngine
from tests.fakes.fetcher import KEY, URL, FakeFetcher, small_wav
from tests.pipeline import activities

MEDIA_URL = "https://media.example.com/clip.wav"


def make_client(fetcher: FakeFetcher, settings: Settings) -> FetchClient:
    return FetchClient(
        URL, KEY, timeout_sec=settings.fetch_timeout_sec, transport=fetcher.transport
    )


def open_stream(client: FetchClient) -> Any:
    # The fake enforces the cap it is handed, so a client-streaming test must allow the
    # whole small_wav body (it is testing headers/mapping, not the cap).
    return client.stream(MEDIA_URL, max_bytes=64 * 1024, max_duration_seconds=60.0)


def cpu(services: Services, settings: Settings, fetcher: FakeFetcher | None) -> CpuActivities:
    return activities(services, settings, FakeEngine(), fetcher)[0]


async def make_url_job(services: Services, url: str = MEDIA_URL) -> str:
    job_id = uuid.uuid4().hex
    await services.jobs.create(
        {
            "id": job_id,
            "workflow_id": f"transcription-{job_id}",
            "engine": "faster-whisper",
            "language": None,
            "word_timestamps": False,
            "options": {},
            "formats": ["json"],
            "request_fingerprint": "f" * 64,
            "source_url": url,
        }
    )
    return job_id


# -- Client (task 4.2) --------------------------------------------------------------------


def test_downloading_slice_sits_under_preparing_without_reshuffling_it() -> None:
    # D5: `downloading` is (0, 0.05); the URL job's opening `preparing` mark starts
    # exactly where downloading ends, and the upload path's preparing is unchanged.
    assert stage_progress("downloading", 0.0) == 0.0
    assert stage_progress("downloading", 1.0) == 0.05
    assert stage_progress("preparing", 0.0) == 0.0 and stage_progress("preparing", 1.0) == 0.1


async def test_client_streams_media_and_sends_the_documented_request(
    settings: Settings, fake_fetcher: FakeFetcher
) -> None:
    client = make_client(fake_fetcher, settings)
    async with client.stream(MEDIA_URL, max_bytes=64 * 1024, max_duration_seconds=60.0) as (
        head,
        chunks,
    ):
        body = b"".join([chunk async for chunk in chunks])
    await client.close()
    assert body == fake_fetcher.media
    assert (head.filename, head.content_type, head.duration_seconds) == (
        "clip.wav", "audio/wav", 1.0
    )  # fmt: skip
    assert fake_fetcher.calls == [
        {"url": MEDIA_URL, "max_bytes": 64 * 1024, "max_duration_seconds": 60.0}
    ]  # fmt: skip


async def test_client_aborts_when_the_media_exceeds_the_request_cap(
    settings: Settings, fake_fetcher: FakeFetcher
) -> None:
    # The fake enforces the cap like the real fetcher; an over-cap body surfaces to the
    # client as a broken stream, not a clean body (this is why the core keeps its own cap).
    client = make_client(fake_fetcher, settings)
    with pytest.raises(FetchFailure) as aborted:
        async with client.stream(MEDIA_URL, max_bytes=1024, max_duration_seconds=60.0) as (
            _,
            chunks,
        ):
            async for _ in chunks:
                pass
    await client.close()
    assert aborted.value.job_code == "media_unavailable" and aborted.value.retryable


async def test_client_missing_headers_read_as_none(
    settings: Settings, fake_fetcher: FakeFetcher
) -> None:
    fake_fetcher.duration = None
    fake_fetcher.content_type = ""
    client = make_client(fake_fetcher, settings)
    async with client.stream(MEDIA_URL, max_bytes=64 * 1024, max_duration_seconds=60.0) as (
        head,
        chunks,
    ):
        b"".join([chunk async for chunk in chunks])
    await client.close()
    assert head.duration_seconds is None and head.content_type is None


@pytest.mark.parametrize(
    ("code", "job_code", "retryable"),
    [
        ("too_large", "media_too_large", False),
        ("too_long", "media_too_long", False),
        ("unavailable", "media_unavailable", False),
        ("refused_address", "media_unavailable", False),  # never retried (R8)
        ("live_stream", "media_unavailable", False),
        ("timeout", "media_unavailable", True),
    ],
)
async def test_client_maps_fetcher_codes(
    settings: Settings, fake_fetcher: FakeFetcher, code: str, job_code: str, retryable: bool
) -> None:
    fake_fetcher.code = code
    client = make_client(fake_fetcher, settings)
    with pytest.raises(FetchFailure) as exc:
        async with open_stream(client):
            pass
    await client.close()
    assert exc.value.job_code == job_code and exc.value.retryable is retryable


async def test_client_keeps_the_fetcher_detail(
    settings: Settings, fake_fetcher: FakeFetcher
) -> None:
    # Issue #7: the cause of a refusal must reach the job error, not just its code.
    fake_fetcher.code = "unavailable"
    fake_fetcher.detail = "HTTP 403 from rr3---sn-abc.googlevideo.com"
    client = make_client(fake_fetcher, settings)
    with pytest.raises(FetchFailure) as exc:
        async with open_stream(client):
            pass
    await client.close()
    assert str(exc.value) == (
        "fetcher refused the URL (unavailable: HTTP 403 from rr3---sn-abc.googlevideo.com)"
    )


async def test_client_caps_the_fetcher_detail(
    settings: Settings, fake_fetcher: FakeFetcher
) -> None:
    # R6: the fetcher's free text is bounded before it reaches the job.
    fake_fetcher.code = "unavailable"
    fake_fetcher.detail = "x" * 1000
    client = make_client(fake_fetcher, settings)
    with pytest.raises(FetchFailure) as exc:
        async with open_stream(client):
            pass
    await client.close()
    assert str(exc.value) == f"fetcher refused the URL (unavailable: {'x' * 300})"


async def test_client_skips_a_detail_that_only_repeats_the_code(
    settings: Settings, fake_fetcher: FakeFetcher
) -> None:
    # D5: an old fetcher sends the code as its detail; say it once.
    fake_fetcher.code = "unavailable"
    fake_fetcher.detail = "unavailable"
    client = make_client(fake_fetcher, settings)
    with pytest.raises(FetchFailure) as exc:
        async with open_stream(client):
            pass
    await client.close()
    assert str(exc.value) == "fetcher refused the URL (unavailable)"


async def test_client_keeps_an_uncoded_reply_out_of_the_job(settings: Settings) -> None:
    # R7 covers the fetcher's coded failures; its auth reply is not a client's business.
    def unauthorized(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(401, json={"detail": "missing or invalid fetch API key"})

    client = FetchClient(URL, KEY, transport=httpx.MockTransport(unauthorized))
    with pytest.raises(FetchFailure) as exc:
        async with open_stream(client):
            pass
    await client.close()
    assert str(exc.value) == "fetcher refused the URL (401)"


async def test_client_treats_a_transport_outage_as_retryable(
    settings: Settings, fake_fetcher: FakeFetcher
) -> None:
    fake_fetcher.fail_times = 1
    client = make_client(fake_fetcher, settings)
    with pytest.raises(FetchFailure) as outage:
        async with open_stream(client):
            pass
    await client.close()
    assert outage.value.job_code == "media_unavailable" and outage.value.retryable


async def test_client_retries_an_uncoded_server_error(settings: Settings) -> None:
    def crash(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(502, text="bad gateway")

    client = FetchClient(URL, KEY, transport=httpx.MockTransport(crash))
    with pytest.raises(FetchFailure) as bad_gateway:
        async with open_stream(client):
            pass
    await client.close()
    assert bad_gateway.value.job_code == "media_unavailable" and bad_gateway.value.retryable


# -- Activity (task 4.3) ------------------------------------------------------------------


async def test_fetch_stores_source_and_artifact(
    services: Services, settings: Settings, fake_fetcher: FakeFetcher
) -> None:
    job_id = await make_url_job(services)
    await ActivityEnvironment().run(
        cpu(services, settings, fake_fetcher).fetch_media, FetchMediaInput(job_id, url=MEDIA_URL)
    )
    job = await services.jobs.get(job_id)
    assert job is not None
    assert job.source_filename == "clip.wav"
    assert job.source_content_type == "audio/wav"
    assert job.source_size == len(fake_fetcher.media)
    assert job.source_sha256 == hashlib.sha256(fake_fetcher.media).hexdigest()
    assert job.source_key is not None and job.source_key.startswith(f"jobs/{job_id}/source/")
    assert job.stage == "downloading"
    assert await services.store.read_bytes(job.source_key) == fake_fetcher.media
    artifact = await services.artifacts.get(job_id, kind="source", format="wav")
    assert artifact is not None and artifact.sha256 == job.source_sha256
    assert list(services.store.staging_dir.iterdir()) == []


async def test_retry_with_a_newer_filename_leaves_no_orphan(
    services: Services, settings: Settings, fake_fetcher: FakeFetcher
) -> None:
    """A retried fetch may carry a different `x-filename`; it overwrites the one object."""
    job_id = await make_url_job(services)
    activity = cpu(services, settings, fake_fetcher)
    env = ActivityEnvironment()
    await env.run(activity.fetch_media, FetchMediaInput(job_id, url=MEDIA_URL))
    first = (await services.jobs.get(job_id)).source_key
    assert first is not None and first.endswith("/source/1")
    fake_fetcher.filename = "other.wav"
    fake_fetcher.media = small_wav(seconds=2.0)
    await env.run(activity.fetch_media, FetchMediaInput(job_id, url=MEDIA_URL))
    job = await services.jobs.get(job_id)
    assert job is not None and job.source_key == first  # same attempt -> same key, overwritten
    assert job.source_filename == "other.wav"
    assert job.source_sha256 == hashlib.sha256(fake_fetcher.media).hexdigest()
    assert await services.store.read_bytes(first) == fake_fetcher.media  # new bytes won
    source_dir = services.store.root / "jobs" / job_id / "source"
    assert [p.name for p in source_dir.iterdir()] == ["1"]  # exactly one object
    assert list(services.store.staging_dir.iterdir()) == []


async def _expect_activity_error(
    services: Services,
    settings: Settings,
    fetcher: FakeFetcher,
    job_id: str,
) -> ApplicationError:
    with pytest.raises(ApplicationError) as exc:
        await ActivityEnvironment().run(
            cpu(services, settings, fetcher).fetch_media, FetchMediaInput(job_id, url=MEDIA_URL)
        )
    return exc.value


async def test_bad_header_maps_to_media_invalid(
    services: Services, settings: Settings, fake_fetcher: FakeFetcher
) -> None:
    fake_fetcher.media = b"this is not media" * 512
    job_id = await make_url_job(services)
    error = await _expect_activity_error(services, settings, fake_fetcher, job_id)
    assert error.type == "media_invalid" and error.non_retryable
    job = await services.jobs.get(job_id)
    assert job is not None and job.source_key is None
    assert list(services.store.staging_dir.iterdir()) == []


async def test_disallowed_extension_maps_to_media_invalid(
    services: Services, settings: Settings, fake_fetcher: FakeFetcher
) -> None:
    fake_fetcher.filename = "payload.exe"
    job_id = await make_url_job(services)
    error = await _expect_activity_error(services, settings, fake_fetcher, job_id)
    assert error.type == "media_invalid" and error.non_retryable
    job = await services.jobs.get(job_id)
    assert job is not None and job.source_key is None


async def test_byte_cap_aborts_as_media_too_large(
    services: Services, settings: Settings, fake_fetcher: FakeFetcher
) -> None:
    fake_fetcher.media = small_wav() + b"\x00" * (settings.max_upload_bytes + 1)
    job_id = await make_url_job(services)
    error = await _expect_activity_error(services, settings, fake_fetcher, job_id)
    # The core's own writer is authoritative: the over-limit media is a non-retryable
    # media_too_large (not a retryable media_unavailable), detected on the first attempt.
    assert error.type == "media_too_large" and error.non_retryable
    assert len(fake_fetcher.calls) == 1
    job = await services.jobs.get(job_id)
    assert job is not None and job.source_key is None
    assert list(services.store.staging_dir.iterdir()) == []


async def test_announced_duration_over_the_limit_is_media_too_long(
    services: Services, settings: Settings, fake_fetcher: FakeFetcher
) -> None:
    fake_fetcher.duration = settings.max_media_duration_sec + 1
    job_id = await make_url_job(services)
    error = await _expect_activity_error(services, settings, fake_fetcher, job_id)
    assert error.type == "media_too_long" and error.non_retryable


async def test_unknown_duration_media_fails_the_probe_as_media_too_long(
    services: Services, settings: Settings, fake_fetcher: FakeFetcher
) -> None:
    """R14 scenario 2: the fetcher cannot determine duration, the media is under the byte cap
    but over the duration limit — `fetch_media` must accept it and the `prepare_media` probe
    must reject it as `media_too_long` (not silently pass, which is what a fetch guard that
    rejected on `duration is None` would regress)."""
    limited = settings.model_copy(update={"max_media_duration_sec": 0.5})
    fake_fetcher.duration = None  # fetcher cannot announce a duration -> no early fetch rejection
    fake_fetcher.media = small_wav(seconds=2.0)  # ~2s, far under the byte cap
    job_id = await make_url_job(services)
    activity = cpu(services, limited, fake_fetcher)
    env = ActivityEnvironment()
    await env.run(activity.fetch_media, FetchMediaInput(job_id, url=MEDIA_URL))
    assert (await services.jobs.get(job_id)).source_key is not None  # fetched, not rejected early
    with pytest.raises(ApplicationError) as exc:
        await env.run(activity.prepare_media, PrepareMediaInput(job_id))
    assert exc.value.type == "media_too_long" and exc.value.non_retryable


async def test_definitive_refusal_is_not_retryable(
    services: Services, settings: Settings, fake_fetcher: FakeFetcher
) -> None:
    fake_fetcher.code = "unavailable"
    job_id = await make_url_job(services)
    error = await _expect_activity_error(services, settings, fake_fetcher, job_id)
    assert error.type == "media_unavailable" and error.non_retryable
    assert "unavailable: nope" in str(error)  # the fetcher's detail reaches the job error
    assert len(fake_fetcher.calls) == 1


async def test_outage_is_retryable(
    services: Services, settings: Settings, fake_fetcher: FakeFetcher
) -> None:
    fake_fetcher.fail_times = 1
    job_id = await make_url_job(services)
    error = await _expect_activity_error(services, settings, fake_fetcher, job_id)
    assert error.type == "media_unavailable" and not error.non_retryable


def _tmp(services: Services, name: str, data: bytes) -> Path:
    path = reserve_temp_path(services.store.staging_dir, prefix=f".{name}", suffix=".part")
    path.write_bytes(data)
    return path


async def test_higher_attempt_reclaims_lower_objects_even_from_a_stale_snapshot(
    services: Services, settings: Settings, fake_fetcher: FakeFetcher
) -> None:
    """A winning higher attempt reclaims a lower attempt's object using the committed row,
    not its fetch-start snapshot — which is stale (NULL) under a heartbeat-timeout overlap (M1).
    """
    job_id = await make_url_job(services)
    activity = cpu(services, settings, fake_fetcher)
    media_a, media_b = small_wav(seconds=1.0), small_wav(seconds=2.0)
    # The snapshot each attempt really loads at fetch start, before any commit lands.
    stale = await services.jobs.get(job_id)
    assert stale is not None and stale.source_key is None

    # A lower attempt commits first (superseded a moment later).
    await activity._record_source(
        await services.jobs.get(job_id), _tmp(services, "a", media_a), "a.wav", "audio/wav", 1
    )
    # The retry supersedes it while carrying the stale (NULL) snapshot — the real overlap; the
    # winner's reclaim is the only thing that can remove the lower attempt's committed object.
    await activity._record_source(stale, _tmp(services, "b", media_b), "b.wav", "audio/wav", 2)

    landed = await services.jobs.get(job_id)
    assert landed is not None and landed.source_key == source_object_key(job_id, 2)
    assert await services.store.read_bytes(landed.source_key) == media_b
    assert landed.source_filename == "b.wav"
    source_dir = services.store.root / "jobs" / job_id / "source"
    assert [p.name for p in source_dir.iterdir()] == ["2"]  # lower committed object reclaimed
    # The reclaimed lower artifact row must not dangle at the deleted object.
    src = await services.artifacts.for_job(job_id, kind="source")
    assert [a.storage_key for a in src] == [source_object_key(job_id, 2)]
    assert list(services.store.staging_dir.iterdir()) == []


async def test_higher_attempt_reclaims_a_leaked_unrecorded_object(
    services: Services, settings: Settings, fake_fetcher: FakeFetcher
) -> None:
    """An attempt that died between `put_file` and `set_source` leaves an object with no DB
    reference; the next attempt's commit still sweeps it, so nothing is orphaned (M2)."""
    job_id = await make_url_job(services)
    activity = cpu(services, settings, fake_fetcher)
    leaked = _tmp(services, "leak", small_wav(seconds=1.0))
    await services.store.put_file(
        source_object_key(job_id, 1), leaked
    )  # object only, never recorded
    assert (await services.jobs.get(job_id)).source_key is None

    # The retry (attempt 2) completes; its fetch-start snapshot has source_key=None, yet it
    # must still sweep the lower attempt's leaked `source/1`.
    await activity._record_source(
        await services.jobs.get(job_id),
        _tmp(services, "b", small_wav(seconds=2.0)),
        "b.wav",
        "audio/wav",
        2,
    )
    landed = await services.jobs.get(job_id)
    assert landed is not None and landed.source_key == source_object_key(job_id, 2)
    source_dir = services.store.root / "jobs" / job_id / "source"
    assert [p.name for p in source_dir.iterdir()] == ["2"]  # leaked source/1 reclaimed


async def test_commit_finishes_despite_cancellation(
    services: Services, settings: Settings, fake_fetcher: FakeFetcher
) -> None:
    """The commit is one uninterruptible step (D6, R10): a cancel mid-commit still records.

    Only a cancel during streaming was tested before; this drives a cancellation into the
    `put_file` -> `set_source` window and asserts the source still lands, so a regression
    that made the commit interruptible cannot silently orphan a committed object.
    """
    job_id = await make_url_job(services)
    activity = cpu(services, settings, fake_fetcher)
    job = await services.jobs.get(job_id)
    assert job is not None
    tmp = reserve_temp_path(services.store.staging_dir, prefix=".t", suffix=".part")
    tmp.write_bytes(fake_fetcher.media)
    commit = asyncio.create_task(
        activity._commit_uninterruptible(job, tmp, "clip.wav", "audio/wav", 1)
    )
    await asyncio.sleep(0)  # let put_file / set_source start before cancelling
    commit.cancel()
    with pytest.raises(asyncio.CancelledError):
        await commit
    landed = await services.jobs.get(job_id)
    assert landed is not None and landed.source_key is not None
    assert await services.store.read_bytes(landed.source_key) == fake_fetcher.media
    assert list(services.store.staging_dir.iterdir()) == []  # temp consumed, none left


async def test_activity_without_a_fetcher_is_internal_error(
    services: Services, settings: Settings
) -> None:
    job_id = await make_url_job(services)
    activity = cpu(services, settings, None)
    with pytest.raises(ApplicationError) as exc:
        await ActivityEnvironment().run(
            activity.fetch_media, FetchMediaInput(job_id, url=MEDIA_URL)
        )
    assert exc.value.type == "internal_error"


async def test_late_attempt_leaves_winner_and_progress_intact(
    services: Services,
    settings: Settings,
    fake_fetcher: FakeFetcher,
) -> None:
    from dataclasses import replace

    job_id = await make_url_job(services)
    activity = cpu(services, settings, fake_fetcher)
    req = FetchMediaInput(job_id, url=MEDIA_URL)
    env = ActivityEnvironment()
    env.info = replace(env.info, attempt=2)
    await env.run(activity.fetch_media, req)
    await services.jobs.mark(job_id, "running", stage="preparing", progress=0.05)
    env.info = replace(env.info, attempt=1)
    fake_fetcher.filename = "late.wav"
    await env.run(activity.fetch_media, req)
    job = await services.jobs.get(job_id)
    assert (job.stage, job.progress, job.source_attempt) == ("preparing", 0.05, 2)
    assert services.store.source_attempt_objects(job_id) == {job_id: [source_object_key(job_id, 2)]}
    assert [a.storage_key for a in await services.artifacts.for_job(job_id, kind="source")] == [
        job.source_key
    ]


async def test_terminal_cleanup_reclaims_unrecorded_attempts(
    services: Services,
    settings: Settings,
    fake_fetcher: FakeFetcher,
) -> None:
    from mx_transcription.workers.types import MarkJobInput

    job_id = await make_url_job(services)
    activity = cpu(services, settings, fake_fetcher)
    for attempt in (1, 2, 3):
        await services.store.put_bytes(source_object_key(job_id, attempt), fake_fetcher.media)
    await activity.reclaim_terminal_sources()
    assert len(services.store.source_attempt_objects(job_id)[job_id]) == 3
    await ActivityEnvironment().run(activity.mark_job, MarkJobInput(job_id, "failed"))
    assert services.store.source_attempt_objects(job_id) == {}


async def test_paused_lower_commit_cannot_replace_winning_artifact(
    services: Services,
    settings: Settings,
    fake_fetcher: FakeFetcher,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job_id = await make_url_job(services)
    activity = cpu(services, settings, fake_fetcher)
    job = await services.jobs.get(job_id)
    committed, resume = asyncio.Event(), asyncio.Event()
    set_source = services.jobs.set_source

    async def pause_lower(*args: Any, **kwargs: Any) -> bool:
        won = await set_source(*args, **kwargs)
        if kwargs["attempt"] == 1:
            committed.set()
            await resume.wait()
        return won

    monkeypatch.setattr(services.jobs, "set_source", pause_lower)
    lower = asyncio.create_task(
        activity._record_source(job, _tmp(services, "lower", b"old"), "old.wav", "audio/wav", 1)
    )
    try:
        await asyncio.wait_for(committed.wait(), 5)
        await activity._record_source(
            job, _tmp(services, "higher", b"new"), "new.mp3", "audio/mpeg", 2
        )
    finally:
        resume.set()
        await lower
    (artifact,) = await services.artifacts.for_job(job_id, kind="source")
    assert artifact.storage_key == source_object_key(job_id, 2)
    assert await services.store.read_bytes(artifact.storage_key) == b"new"


@pytest.mark.parametrize(
    "step", ["fetch_media", "prepare_media", "finalize_transcript"], ids=lambda step: step
)
@pytest.mark.parametrize(
    "outcome", ["cancelled", "failed", "complete", "deleted"], ids=lambda outcome: outcome
)
async def test_media_activities_refuse_terminal_jobs(
    services: Services,
    settings: Settings,
    fake_fetcher: FakeFetcher,
    step: str,
    outcome: str,
) -> None:
    job_id = await make_url_job(services)
    status = "cancelled" if outcome == "deleted" else outcome
    assert await services.jobs.mark(job_id, status, stage="done")
    if outcome == "deleted":
        assert await services.jobs.delete(job_id)
    activity = cpu(services, settings, fake_fetcher)
    env = ActivityEnvironment()
    request = {
        "fetch_media": FetchMediaInput(job_id, url=MEDIA_URL),
        "prepare_media": PrepareMediaInput(job_id),
        "finalize_transcript": FinalizeTranscriptInput(job_id, "missing-result.json", ["json"]),
    }[step]
    with pytest.raises(ApplicationError) as exc:
        await env.run(getattr(activity, step), request)
    assert exc.value.type == "internal_error" and exc.value.non_retryable
    expected = (
        f"job {job_id} no longer exists"
        if outcome == "deleted"
        else f"job {job_id} is no longer active"
    )
    assert expected in str(exc.value)
    assert fake_fetcher.calls == []


async def test_mark_job_logs_cancel_requested_refusal(
    services: Services,
    settings: Settings,
    fake_fetcher: FakeFetcher,
    caplog: pytest.LogCaptureFixture,
) -> None:
    job_id = await make_url_job(services)
    assert await services.jobs.request_cancel(job_id)
    activity = cpu(services, settings, fake_fetcher)
    with caplog.at_level(logging.INFO):
        updated = await ActivityEnvironment().run(
            activity.mark_job, MarkJobInput(job_id, "running", stage="preparing")
        )
    assert updated is False
    assert any(
        "refused status running" in record.message
        and "cancellation requested" in record.message
        for record in caplog.records
    )
