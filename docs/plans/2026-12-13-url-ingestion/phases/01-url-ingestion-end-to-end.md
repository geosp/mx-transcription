---
phase: 1
title: URL ingestion end to end
status: impl-reviewed
branch: feat-url-ingestion
base: 7b50f16c5fb8ffc019aca9248f4473eb7cd59117
delivers: [R1, R2, R3, R4, R5, R6, R7, R8, R9, R10, R11, R12, R13, R14, R15]
design_review: { status: passed, rounds: 2, last: 2026-12-13 }
impl_review: { status: passed, rounds: 4, last: 2026-12-14 }
approved: 2026-12-13
---

# Phase 01 · URL ingestion end to end

## Goal

A client can submit a media URL to `POST /api/v1/transcriptions/from-url`; the job downloads via the
isolated yt-dlp fetcher and completes like an upload; SSRF controls, limits, idempotency, discovery
and docs are in place.

## Tasks

### 1. Fetcher service (`fetchers/yt-dlp/`)

- [x] 1.1 Project skeleton mirroring `engines/faster-whisper`: own `pyproject.toml` (deps: yt-dlp default extras, fastapi, uvicorn), own `uv.lock`, README (D1). Verify: `cd fetchers/yt-dlp && uv lock --check && uv run python -c "import mx_fetcher_yt_dlp.server"`.
- [x] 1.2 Server: `GET /health`, `POST /v1/fetch` with bearer `FETCH_API_KEY`, streamed media with `x-filename/x-content-type/x-duration-seconds` headers (`x-filename` extension normalized to the core allowlist for the returned container), JSON error codes, wall-time cap, `noplaylist`, audio-only preference, no cookies/config/cache/external downloader (D1, notes.md#d1). Verify: local server test drives each code path.
- [x] 1.3 Address guard over page and selected media URLs: http(s) only, refuse loopback/private/link-local/CGNAT/multicast/reserved (incl. IPv6); test-only `FETCHER_ALLOW_PRIVATE` flag (R5, D3, notes.md#d3). Verify: guard unit tests + live refusal against a loopback URL with the flag off.
- [x] 1.4 Dockerfile: `python:3.12-slim` + yt-dlp + FFmpeg + Deno, two-step `uv sync --locked`, non-root, port 8192 (D1). Verify: `docker build` succeeds; container `/health` answers.
- [x] 1.5 Fetcher tests: local stdlib HTTP server + `FETCHER_ALLOW_PRIVATE`; guard matrix, byte/duration limits, every error code, auth, import-isolation test (notes.md "Testing plan"). Verify: `cd fetchers/yt-dlp && uv run pytest` green.

### 2. Core config, domain, persistence

- [x] 2.1 Settings: `fetcher_url`, `fetch_api_key`, `fetch_timeout_sec` (default 1800), `url_ingestion_enabled` default = (fetcher_url set) (D7); add `env_ignore_empty=True` to `Settings` so compose's empty defaults fall back instead of failing bool parsing. Verify: unit checks on defaults, explicit override, and `URL_INGESTION_ENABLED=""` falling back.
- [x] 2.2 `domain/jobs.py`: add `media_unavailable`, `media_too_large` to `JobErrorCode`; add `downloading` stage with slice (0, 0.05); `preparing` slice unchanged (D5, D8, notes.md slices). Verify: existing progress tests pass; new slice assertion.
- [x] 2.3 Migration `0002`: add nullable `transcription_jobs.source_url` (String 2048); make `source_filename/source_size/source_sha256/source_key` nullable (`source_content_type` already is; F1 fix); widen `JobRecord` fields and add `JobRepository.set_source` writing the five source fields after download (Impact, D6). Verify: `uv run alembic upgrade head` on a fresh DB matches models (metadata diff empty); repo test creates a URL job (null source fields) then sets them.
- [x] 2.4 `GET /api/v1/capabilities` gains `url_ingestion` block: enabled, `max_bytes` (= `max_upload_bytes`), `max_duration_seconds` (R11). Verify: capabilities test for flag on/off.

### 3. API

- [x] 3.1 `POST /api/v1/transcriptions/from-url`: JSON body (`url`, `engine`, `language`, `word_timestamps`, `formats`, `options`); URL validation (scheme, ≤2048 chars, no credentials, no literal refused IP) → 422 `validation_error`, no job (R13); engine/capability gating via the existing `gate_submission`; ingestion disabled → new `ingestion_disabled` ErrorCode (409) in `api/errors.py` (R15, D7); 202 + `Location` (R1). Verify: API tests for the validation matrix, disabled refusal and 202 shape.
- [x] 3.2 Idempotency: store `source_url`; fingerprint = upload-path canonicalization with `url` replacing `source` (D4); replay/conflict through the existing `_replay`/`DuplicateIdempotencyKey` machinery (R3, R12). Verify: replay returns 200 + `Idempotent-Replayed`; conflict returns 409 `idempotency_conflict`.
- [x] 3.3 `SourceOut`: add `url`, make `filename/content_type/size_bytes/sha256` optional for not-yet-downloaded URL jobs, and have `job_out` read them null-safely; regenerate `docs/openapi.json` (R11, F1 fix). Verify: response of a fresh URL job shows `url` set and source fields null; `uv run python -m mx_transcription.api.openapi --check` passes.
- [x] 3.4 API tests: URL validation (R13), 202, replay + conflict (R3, R12), disabled refusal (R15), capabilities block (R11) (notes.md "Testing plan"). Verify: `uv run pytest tests/test_url_submit.py tests/test_capabilities.py` green.

### 4. Workflow and fetch activity

- [x] 4.1 `TranscriptionInput.source_url`; workflow runs `fetch_media` (CPU queue, `WAIT_CANCELLATION_COMPLETED`, heartbeat timeout 60 s, `start_to_close = FETCH_TIMEOUT_SEC + 120`) before `prepare_media` only when set; marks `downloading`, reports `downloading` as the failing stage when the fetch itself fails, and its opening `preparing` mark reports 0.05 for URL jobs so progress never moves backward (R1, R2, D5). Verify: upload-path workflow test unchanged passes; new test shows activity order and a monotonic progress trace; a fetch failure leaves `stage=downloading`.
- [x] 4.2 Fetch client in core: httpx streaming POST to `fetcher_url` with bearer key and `fetch_timeout_sec`, injectable transport like `transcription/registry.py` (D6). Verify: client unit test against `httpx.MockTransport`.
- [x] 4.3 `fetch_media` activity: stream through `BoundedFileWriter` (its own staging file, `max_upload_bytes` cap, running SHA-256), sniff leading bytes + extension via the upload path's `validate_media_header`/`check_filename`, duration check, `source/` prefix cleanup, `put_file` at `source_key`, `set_source` + `source` artifact, `set_progress` writes with `HeartbeatPacemaker` byte details (D6, R7, R10, R14, notes.md#d6). Verify: activity test stores exact bytes + sha, rejects a bad header (`media_invalid`), aborts at cap, leaves no staging/orphan files.
- [x] 4.4 Error/retry policy: map fetcher codes per notes.md#d8; typed non-retryable `media_unavailable`/`media_too_large`/`media_too_long`; bounded retries (3 attempts, 2 s) for connection-level failures only (R8, R9). Verify: workflow tests assert attempt counts.
- [x] 4.5 Cancellation mid-download deletes the staging file and ends `cancelled` (R10). Verify: workflow cancel test asserts no `source` key in storage.
- [x] 4.6 Workflow tests with a fake fetcher (`MockTransport`): success, not-retried `media_unavailable`, outage retried then success, too-large, cancel-mid-download (notes.md "Testing plan"). Verify: `uv run pytest tests/test_workflow.py` green.

### 5. Compose and isolation

- [x] 5.1 Compose: `fetch` internal network; `fetcher` service built from `context: ../fetchers/yt-dlp`, image `mx-transcription/yt-dlp-fetcher:${MX_TRANSCRIPTION_TAG:-local}`, on `egress` + `fetch`, no host port, env `FETCH_API_KEY` + `FETCH_TIMEOUT_SEC` only; cpu-worker joins `fetch`; `x-app-environment` gains `FETCHER_URL: ${FETCHER_URL:-}`, `FETCH_API_KEY: ${FETCH_API_KEY:-}`, `URL_INGESTION_ENABLED: ${URL_INGESTION_ENABLED:-}` (optional defaults — no existing deployment breaks) and `FETCH_TIMEOUT_SEC` with a default; `.env.example` documents them in an optional block, not "Required secrets" (D2, D7, R6). Verify: `docker compose config` renders without the vars set; stack smoke test with a real public URL completes.
- [x] 5.2 Isolation tests: new `tests/test_dependency_isolation.py` test asserting `fetchers/yt-dlp/pyproject.toml` has yt-dlp and no temporalio/sqlalchemy/asyncpg/mx-transcription; root ruff `extend-exclude` gains `fetchers` (R4). Verify: all four existing isolation tests pass unchanged + new test green.
- [x] 5.3 Fetcher egress check: documented operator test (no route from `fetch` to postgres/temporal/api/engine) + compose topology assertion (R6). Verify: `docker exec` connection attempts fail, documented in getting-started operations.

### 6. Docs

- [x] 6.1 `docs/api.md`: `from-url` under "Submitting media", `downloading` stage + new slices, new error codes, idempotency-by-URL. Verify: prose review against R1–R3, R11.
- [x] 6.2 `docs/architecture.md`: fetcher in Components + package layout; replace the "URL ingestion" security-table row with the controls; residual redirect risk wording (D3). Verify: row wording matches plan Assumptions/Risks.
- [x] 6.3 `docs/getting-started.md`: fetcher row in services table, new env vars in config table, fetcher test block, rollback note (drain/cancel URL jobs before reverting, per Rollout & rollback); drop the dangling `docs/deployment.md` reference from `deploy/docker-compose.yml:1`. Verify: tables match compose; comment points at getting-started.
- [x] 6.4 `docs/decision-log.md`: add the next numbered entry for the fetcher service + network isolation, and update `docs/source-extraction.md`'s URL-ingestion row DEFER → implemented. Verify: entries read back against D1–D3.
