# Notes · URL ingestion

Evidence and mechanics behind `plan.md`. Plan sections link here; nothing here is needed to
understand the plan.

## Current-state anchors

- Upload submit path: `src/mx_transcription/api/transcriptions.py` (`submit_transcription`, `request_fingerprint`, `_replay`); intake via `receive_upload` in `api/uploads.py` with `BoundedFileWriter` (`storage/files.py:69–114`) hashing while enforcing the byte cap.
- Engine/capability gating reused as-is: `parse_fields` → `resolve_engine` → `gate_submission` (`api/engines.py:121–163`).
- Capabilities endpoint: `api/app.py:183–206`, models `UploadLimits`/`Capabilities` beside it.
- Job model source columns: `persistence/models.py:87–91`; single migration `migrations/versions/0001_initial_schema.py` (4-digit revs, next is `0002`).
- Stages and job error codes: `domain/jobs.py` (`JobStage`, `STAGE_PROGRESS`, `JobErrorCode`).
- Workflow: `workers/workflows.py` (activity order, timeouts/retries table at :59–78, cancellation at :170–185); types in `workers/types.py`; CPU activities in `workers/cpu_activities.py` (`_fail` typed `ApplicationError`, `HeartbeatPacemaker` from `workers/heartbeat.py`).
- Engine packaging template: `engines/faster-whisper/` (own lock, two-step `uv sync --locked` Dockerfile, `ENGINE_API_KEY` bearer auth, per-project tests incl. an import-isolation test).
- Compose networks today: `backend`, `inference` (internal), `egress` (one-shot model fetch only) — `deploy/docker-compose.yml:222–226`.
- Fake-injection test pattern: `httpx.MockTransport` via `build_provider(..., transport=...)` (`tests/fakes/engine.py`); workflow tests boot a local Temporal with production workers (`tests/test_workflow.py:45–66`).

## d1 · Fetcher HTTP contract

`fetchers/yt-dlp/`, package `mx_fetcher_yt_dlp`, port 8192. Bearer auth (`FETCH_API_KEY`) on `POST /v1/fetch`; `GET /health` unauthenticated like the engine.

Request: `{"url": str, "max_bytes": int, "max_duration_seconds": float}`.

Success: `200` streaming body (best audio-only format, or a combined format only when none exists;
`noplaylist`; no cookies/config/cache/no external downloader) with response headers `x-filename`,
`x-content-type`, `x-duration-seconds` (absent when undeterminable). The fetcher normalizes
`x-filename`'s extension to the core's media allowlist for the container it actually returned. Failure: JSON `{"code": ...}` with one
of `unsupported_url`, `unavailable`, `refused_address`, `too_large`, `too_long`, `live_stream`,
`timeout` — HTTP 4xx/5xx mapping documented in the fetcher README. Wall-time cap `FETCH_TIMEOUT_SEC`
applied cpu-worker-side (client timeout) and inside the fetcher.

Image: `python:3.12-slim` + yt-dlp default extras + FFmpeg + Deno (JS runtime current yt-dlp needs
for YouTube), same two-step `uv sync --locked` layering as the engine Dockerfile.

## d2 · Network topology

| Service | backend | inference | egress | fetch (new, internal) |
| --- | --- | --- | --- | --- |
| api | ✅ | ✅ | | |
| cpu-worker | ✅ | | | ✅ |
| faster-whisper | | ✅ | | |
| fetcher (new) | | | ✅ | ✅ |

Fetcher holds no env secret but `FETCH_API_KEY`; publishes no host port. Verification test asserts
`docker compose config` topology (or documented manual check in getting-started operations notes).

## d3 · Address guard details

The guard is enforced where the socket opens, on the address actually dialed: the fetcher resolves,
checks, and then connects to the checked IP directly (a filter at the socket-connect layer covers
every connection the fetcher's Python process makes, including re-resolved DNS and mid-download
redirects). A yt-dlp JS-execution subprocess (Deno) that opens its own socket is outside the
in-process guard, so it is layered with the fetcher's network isolation (R6): egress-only, with the
internal `fetch` network reaching nothing but the cpu worker, so no subprocess path can reach an
internal service either. For every
connection: scheme ∈ {http, https}; refuse loopback, RFC1918, link-local, CGNAT (100.64.0.0/10),
multicast or reserved answers (IPv6 equivalents included). The page URL and every media URL
yt-dlp selects are guarded before any bytes flow. A test-only setting (`FETCHER_ALLOW_PRIVATE=true`,
never set in compose) lets fetcher tests run against a local HTTP server. Defense-in-depth note for
deployment docs: operators who want it block private ranges for the `egress` network at the host
firewall.

## d4 · URL validation and fingerprint

API-side (`from-url`): scheme http/https; length cap (2048); no userinfo/credentials; host not a
literal IP in a refused range — each refusal is a 422 `validation_error` and no job is created (R13;
the fetcher-side guard R5 covers everything else). Normalization for the fingerprint: lowercase scheme+host, drop
fragment, keep query (query often selects the media). Fingerprint input: the upload path's JSON
canonicalization (`transcriptions.py:269–282`) with the key `source` replaced by `url` = the
normalized URL. Job stores the raw submitted URL in `source_url`; `SourceOut.url` returns it.

## d6 · fetch_media activity mechanics

New `FETCH_MEDIA_ACTIVITY = "fetch_media"` on `CPU_TASK_QUEUE`, run by the workflow before
`prepare_media` only when `TranscriptionInput.source_url` is set (replay-safe: old histories never
enter the branch). Activity options match the existing pattern: heartbeat timeout 60 s,
`start_to_close = FETCH_TIMEOUT_SEC + 120` (so a stalled attempt is bounded even if the client
timeout misfires), `ActivityCancellationType.WAIT_CANCELLATION_COMPLETED`, 3 attempts / 2 s initial.
Client: `httpx` streaming POST with `FETCH_TIMEOUT_SEC`, bearer `FETCH_API_KEY`; follows the
`transcription/registry.py` transport-injection pattern so tests pass a `MockTransport` fake fetcher.

Steps: mark `running/downloading/0.0`; stream through `BoundedFileWriter(max_bytes=MAX_UPLOAD_BYTES, directory=store.staging_dir)` — it reserves and owns its staging file (`storage/files.py:69–114`), capping bytes and hashing as it writes, and deletes its file on any early exit; after the first 16 bytes, apply the upload path's `validate_media_header` + `check_filename` (`media/sniff.py`, `api/uploads.py`) → rejection maps to non-retryable `media_invalid`; check reported duration → non-retryable `media_too_long`; delete any `source/` objects under the job prefix (a retry may carry a different `x-filename` — no orphans); commit as one uninterruptible step — `put_file` at `source_key(job_id, x-filename)`, then `JobRepository.set_source` (`source_filename/content_type/size/sha256/key`; `source_url` was set at submit), then the `kind="source"` artifact, with no cancellation checkpoint between them so a cancel cannot land after the object commits but before the job records its key (mirrors the workflow's `_finish_uninterruptible`); write progress with `jobs.set_progress` (the `HeartbeatPacemaker` carries byte-count details only, it does not touch `job.progress`); map fetcher error codes per d8; `ApplicationError(type=code, non_retryable=...)` — non-retryable for the typed media codes, retryable only for connection-level failures. Cancellation: mid-stream abort deletes the staging file (mirrors R10). On failure the workflow's failing-stage mark uses `downloading`, not `preparing`. `prepare_media` then runs unchanged and its probe re-checks duration.

## d8 · Error mapping

| Fetcher code | Job code | Retried |
| --- | --- | --- |
| `unavailable`, `unsupported_url`, `refused_address`, `live_stream` | `media_unavailable` | no |
| `too_large` | `media_too_large` | no |
| `too_long` | `media_too_long` | no |
| `timeout`, connection refused/reset, HTTP 5xx | (same type, transient) | yes, bounded |
| heartbeat expiry / wall clock | per workflow `_failure` mapping | as today |

The classification rests on the fetcher choosing its codes correctly: a transient site hiccup that
yt-dlp phrases as "unavailable" will surface as permanent `media_unavailable`. Accepted per issue
#3's acceptance criteria (media_unavailable is not retried); the fetcher must use `timeout`/error for
HTTP 5xx and connection failures, and reserve `unavailable` for definitive removal/privacy/geo
results — covered by fetcher tests.

Bytes failing the media sniff map to the existing `media_invalid`, non-retryable (d6).

## Testing plan

- **Fetcher** (`fetchers/yt-dlp/tests/`): local stdlib HTTP server serving a small media file under `FETCHER_ALLOW_PRIVATE=true`; guard cases (literal IPs, names resolving private, schemes); byte/duration/wall limits; every error code; bearer auth; an import-isolation test mirroring the engine's.
- **API** (`tests/test_api.py` or a new `test_url_submit.py`): URL validation matrix, 202 shape, replay + conflict (R3), gating when flag off, capabilities block.
- **Workflow** (`tests/test_workflow.py` + a fake fetcher with `MockTransport` injected into the CPU activity build): success, `media_unavailable` not retried, outage retried then succeeds, too-large aborts and stores nothing durable, cancel mid-download (pattern of `slow_mark`).
- **Isolation**: new dependency-isolation test for `fetchers/yt-dlp/pyproject.toml`; compose topology check; `test_openapi.py` forces regeneration.

## Progress slices (D5)

| Stage | before | after |
| --- | --- | --- |
| queued | (0, 0) | (0, 0) |
| downloading | — | (0, 0.05) new |
| preparing | (0, 0.1) | unchanged (a job is in one stage at a time; no overlap concern) |
| transcribing | (0.1, 0.9) | unchanged |
| finalizing | (0.9, 1.0) | unchanged |
| done | (1, 1) | (1, 1) |

Wall-time caps: the core client caps the fetch at `FETCH_TIMEOUT_SEC`; the fetcher container receives the same value as its own cap (task 5.1), so neither side can hang past it; the activity's `start_to_close` adds 120 s of slack for the final flush (d6).

## Implementation verification log (2026-12-14)

- Core: `ruff check` + `ruff format --check` + strict `mypy` + `openapi --check` clean; default suite 188 passed; `-m postgres` 6 passed (0002 migration `alembic check` clean on a fresh database); fetcher project 48 passed.
- Compose: `docker compose config` renders with the new vars unset; full stack up with `FETCHER_URL` set; `capabilities.url_ingestion.enabled: true`; a real public URL job (Wikimedia `Example.ogg`) ran `downloading` → … → `complete` with correct transcript and all four artifacts; the documented `docker exec` egress check confirms the fetcher reaches neither postgres/temporal (timeout) nor api/engine (no name resolution).
- Stack smoke caught a real fetcher bug: Wikimedia direct files arrive as one format with `video_ext: "ogg"` and **no** `acodec`/`vcodec` keys, which the first `_select_format` refused as `unsupported_url` ("no downloadable media with audio"). Fixed in `backend.py`: a direct single file with no video codec is offered as-is — the core's probe is the real audio check (a file with no audio stream then fails `media_invalid` there). Regression tests: `fetchers/yt-dlp/tests/test_backend.py`. The fetcher's local-HTTP-server test missed it because local `.wav` serving produces `video_ext: "none"`.
