---
title: URL ingestion via a yt-dlp fetcher service
status: in-progress
created: 2026-12-13
updated: 2026-12-13
risk: rigorous
triggers: [architecture, security, public-contract, migration, persistence, distributed-side-effects]
design_review: { status: passed, rounds: 2, last: 2026-12-13 }
approved: 2026-12-13
adr_review: null
---

# URL ingestion via a yt-dlp fetcher service

## Summary

Clients can submit a media URL instead of uploading a file. A new isolated fetcher service
(yt-dlp) downloads it — except for the refused cases: playlists, live streams and media needing a
login — and the workflow fetches before preparing, then transcribes exactly as for an upload. The
feature is off unless a deployment configures a fetcher.

```text
client ──POST /api/v1/transcriptions/from-url──▶ api ──▶ Temporal job
                                     cpu-worker ──fetch_media──▶ fetcher (yt-dlp, Deno, FFmpeg)
                                     │  streams bytes to staging, then commits to storage
                                     └─ then the unchanged prepare → transcribe → finalize path
networks:  fetcher only on `egress` (internet) + `fetch` (shared with cpu-worker alone)
```

Why now: issue #3 — mx-transcription-mcp cannot install downloaders on the user's machine, so links
don't work at all today. Main risk: SSRF — a submitted URL points at internal services. Controls: the API refuses obviously bad URLs at submit, the fetcher refuses non-public addresses at the
moment it connects (not just when resolving), sits on networks with no route to postgres/Temporal/API/engine, and holds no secret but its own key.

## Why

- `POST /api/v1/transcriptions` accepts only multipart upload (`src/mx_transcription/api/transcriptions.py`). A client given a link must find a downloader and fetch locally; an MCP agent can't, so links simply don't work.
- MxWhisper had this via yt-dlp; the extraction deferred it until SSRF controls existed (`docs/source-extraction.md`, spec §14 of `docs/main-instructions.md`). `docs/architecture.md:198` still says "URL ingestion | Not implemented". This plan adds the feature together with those controls.

## What changes

- New `fetchers/yt-dlp/` service: its own pyproject, lock, Dockerfile (yt-dlp + FFmpeg + Deno) and tests, packaged like `engines/faster-whisper`. Streams back best audio-only media with name/type/duration in headers; typed JSON errors on failure.
- New endpoint `POST /api/v1/transcriptions/from-url` (JSON body, `Idempotency-Key` like uploads), a new `ingestion_disabled` error code, and a `url_ingestion` block in `GET /api/v1/capabilities`; `docs/openapi.json` regenerated.
- Job record: nullable `source_url` column; `source_filename`, `source_size`, `source_sha256` and `source_key` become nullable (`source_content_type` already is) — a URL job learns them only when the download lands; Alembic `0002`. `SourceOut` fields for the source become optional and gain `url`.
- Job record (fetch fencing): Alembic `0003` adds a nullable `source_attempt` column. `fetch_media` writes its downloaded object to a per-attempt key (`jobs/<id>/source/<attempt>`) and records the source with a guarded update that succeeds only while no higher attempt has claimed it (`source_attempt IS NULL OR <= attempt`), so a heartbeat-timeout zombie cannot overwrite a committed source's bytes or provenance; the winning (highest) attempt reclaims every lower attempt's source object and its `source` artifact row.
- Workflow: optional `source_url` on `TranscriptionInput`; a new `fetch_media` activity on the CPU queue before `prepare_media`; new `downloading` stage; new error codes `media_unavailable`, `media_too_large`.
- Compose: `fetcher` service, new internal `fetch` network, four new settings.
- Docs: api, architecture (security table row), getting-started, decision log.

### Non-goals

- Authenticated downloads (cookies/logins), playlists, live streams — refused with `media_unavailable`.
- mx-transcription-mcp's URL tool — tracked in that repository.

## Terms

- **Fetcher**: the new `fetchers/yt-dlp/` HTTP service that turns a URL into streamed media bytes.
- **Source URL**: the client-submitted page or media URL a job fetches instead of uploading.
- **Fingerprint**: the hash bound to an `Idempotency-Key`; today the file's SHA-256 plus request options, here the normalized URL plus options.
- **Address guard**: the fetcher's check, enforced when it opens each socket, that the address dialed is not private/reserved.
- **`downloading`**: new job stage before `preparing`, used only by URL jobs.
- **`fetch` network**: new internal Docker network connecting only cpu-worker and the fetcher.
- **Progress slice**: each stage owns a fixed interval of the 0.0–1.0 progress scale (`STAGE_PROGRESS` in `src/mx_transcription/domain/jobs.py`); a job's progress = its stage's slice, scaled by fraction complete.
- **cpu-worker**: the Temporal worker already running media and finalize activities on queue `transcription-cpu`.
- **Engine**: the existing independent inference service (e.g. `engines/faster-whisper`); the packaging and isolation pattern the fetcher copies.
- **mx-transcription-mcp / MxWhisper**: the MCP server this feature unblocks (it exposes the API to agents; it lives in its own repository) and the predecessor project whose yt-dlp download path was deferred here.
- **Media sniff**: the upload path's two cheap validations before storing — the leading bytes must match a known media header, and the file name's extension must be on an allowlist (`media/sniff.py`, used by `receive_upload`).
- **Duration probe**: `prepare_media` already fails `media_too_long` by ffprobing the stored source, which catches over-long media the fetcher could not measure up front (R14).
- **Source artifact**: the existing `kind="source"` row in the `artifacts` table pointing at the stored source file, so downloads stay listable/retrievable like uploads; URL jobs create it at download time, uploads at submit.
- **BoundedFileWriter / HeartbeatPacemaker**: existing helpers — the first caps bytes and hashes a stream while it writes to its own staging file (`storage/files.py`); the second keeps a long activity's Temporal heartbeat alive with detail payloads (`workers/heartbeat.py`); neither writes job progress.

## Requirements

### R1 · A URL submits a job that transcribes

`POST /api/v1/transcriptions/from-url` takes `{url, engine, language, word_timestamps, formats, options}` and returns 202 with the job; the job runs `downloading → preparing → transcribing → finalizing` and completes with a transcript.
- **Given** a direct link to an audio file, **when** it is submitted, **then** the job completes with the requested artifacts (automated test).
- **Given** a link to a public video, **when** it is submitted, **then** the job completes the same way (verified by the compose smoke test; the automated suite has no external network).

### R2 · Uploads are untouched

Jobs without a `source_url` never run the fetch step, and workflows already in flight replay unchanged.
- **Given** a multipart upload, **when** its workflow runs, **then** no `fetch_media` activity executes and its history is unchanged.

### R3 · Same key and URL replay the original job

A replay with the same `Idempotency-Key` and the same URL returns the original job.
- **Given** a submitted key+URL, **when** the same key+URL arrives again, **then** 200 with `Idempotent-Replayed: true`.

### R12 · Same key with a different URL is a conflict

A submitted `Idempotency-Key` reused with a different URL is refused as a conflict.
- **Given** a submitted key+URL, **when** the same key arrives with a different URL, **then** 409 `idempotency_conflict`.

### R13 · Bad URLs are refused at submit

The API refuses a scheme other than http/https, embedded credentials, a URL longer than 2048 chars, or a literal private/refused IP — before creating any job.
- **Given** a `file://` URL, **when** submitted, **then** 422 `validation_error` and no job exists.
- **Given** a URL whose host is a literal loopback IP, **when** submitted, **then** 422 `validation_error` and no job exists.

### R4 · yt-dlp never enters the core

yt-dlp lives only in `fetchers/yt-dlp/`; the core's existing dependency-ban test passes unchanged and the core reaches the fetcher over HTTP only.
- **Given** the fetcher image built, **when** the core images and root `pyproject.toml` are checked, **then** none contains yt-dlp.

### R5 · The fetcher never dials a non-public address

At connect time — not just resolve time — the fetcher's Python process refuses any socket it opens whose address is loopback, private, link-local, CGNAT, multicast or reserved (IPv4 and IPv6), covering re-resolved DNS (rebinding) and mid-download redirects. The in-process guard does not see a yt-dlp JS-execution subprocess socket, so it is layered with the fetcher's egress-only network (`fetch` as its only internal peer) so it can reach no internal service by any path, and no external downloader is configured so FFmpeg fetches nothing itself (notes.md#d3).
- **Given** a URL whose host resolves to a private address, **when** fetched, **then** the job fails `media_unavailable` and no request reached that address.
- **Given** a host whose DNS answer changes to a private address between check and connect, **when** fetched, **then** the connection is refused and the job fails `media_unavailable`.

### R6 · The fetcher can reach nothing it doesn't need

In the shipped compose, the fetcher joins only `egress` and `fetch`, and cannot open a connection to postgres, Temporal, the API or the engine; its only secret is its own `FETCH_API_KEY`.
- **Given** a running stack, **when** the fetcher tries to reach postgres, Temporal, api or faster-whisper, **then** the connection fails.

### R7 · The byte cap holds while downloading

The activity enforces `MAX_UPLOAD_BYTES` while streaming, and nothing durable is stored past it.
- **Given** media over the byte limit, **when** fetched, **then** the job fails `media_too_large` and at most the limit is stored.

### R14 · Over-long media fails with the existing code

Media whose duration exceeds `MAX_MEDIA_DURATION_SEC` fails `media_too_long`.
- **Given** media whose reported duration exceeds the limit, **when** fetched, **then** the job fails `media_too_long` before the source is committed.
- **Given** media whose duration the fetcher cannot determine, **when** fetched within the byte cap, **then** the existing probe check in `prepare_media` fails `media_too_long` afterwards.

### R8 · Unfetchable media fails with a stable code

Playlists, live streams, removed/private/geo-blocked media and unsupported sites fail `media_unavailable`, without retries.
- **Given** a playlist URL, **when** fetched, **then** the job fails `media_unavailable` on the first attempt.

### R9 · Transient failures retry, bounded

Network-level failures between cpu-worker and fetcher retry a bounded number of times, then fail.
- **Given** the fetcher down at fetch time, **when** it recovers, **then** the job completes; **when** it stays down, **then** the job fails after bounded retries.

### R10 · Cancelling mid-download leaves nothing behind

Cancelling while `downloading` stops the download and ends the job `cancelled` with no partial source file.
- **Given** a job downloading, **when** cancelled, **then** status is `cancelled` and the source key is absent from storage.

### R11 · Clients can discover the feature

`GET /api/v1/capabilities` reports a `url_ingestion` block (enabled, max bytes, max duration).
- **Given** a stack without a fetcher configured, **when** capabilities is read, **then** `url_ingestion.enabled` is false.

### R15 · Disabled ingestion is its own error

When `URL_INGESTION_ENABLED` is false, `from-url` refuses with 409 and the dedicated code `ingestion_disabled`, distinct from every other 409.
- **Given** a stack with ingestion off, **when** `from-url` is called, **then** 409 `ingestion_disabled`.

## Decisions

### D1 · Fetcher as its own service, packaged like the engine

`fetchers/yt-dlp/` mirrors `engines/faster-whisper/`: own pyproject, lock, Dockerfile (yt-dlp + FFmpeg + Deno), tests, bearer-key HTTP API (`GET /health`, `POST /v1/fetch`). Rejected: yt-dlp as a core dependency (bans in `tests/test_dependency_isolation.py`); running yt-dlp inside the cpu-worker (couples site breakage to core releases and defeats R4/R6). Details: notes.md#d1

### D2 · Only the cpu-worker talks to the fetcher

The fetcher joins `egress` plus a new internal `fetch` network shared solely with cpu-worker; the API never contacts it. Rejected: fetcher on `backend` (would reach postgres/Temporal); API-side fetching (holds every job secret and needs the media twice). Details: notes.md#d2

### D3 · Guard at both edges, enforced at connect

The API refuses literal private IPs, credentials and bad schemes at submit (R13); the fetcher enforces the address guard on every socket its Python process opens, on the address actually dialed (R5) — this closes both DNS rebinding and mid-download redirects, which a resolve-only check cannot — and the egress/fetch isolation (R6) backstops any connection made outside that process. Operators who want belt-and-braces block private ranges for `egress` at the host firewall. Rejected: resolve-only guard (defeated by rebinding); API-side-only guard (bypassed by DNS and by media URLs yt-dlp selects).

### D4 · Fingerprint = SHA-256 over normalized URL + options

Same JSON-canonicalization as uploads, with the normalized URL in place of the file SHA-256 (D4 defines the mechanism behind R3/R12). Rejected: fetching to hash the file first (a replay would download the media before the conflict check).

### D5 · `downloading` slice (0.0, 0.05); other slices unchanged

A job is in exactly one stage at a time, so `downloading` needs no reshuffle of `preparing`; upload jobs never enter `downloading`. After a completed download the workflow's opening `preparing` mark reports 0.05 (end of the `downloading` slice) instead of 0.0, so reported progress never moves backward. Rejected: shifting `preparing` to start at 0.05 (pointless churn — the mark adjustment above is per-job-path and cheaper).

### D6 · `fetch_media` streams to storage reusing existing helpers

Stream through `BoundedFileWriter` (byte cap + SHA-256 as it writes, into its own staging file). Then: validate the leading bytes and extension like uploads do, rejecting as `media_invalid`; delete any `source/` objects an earlier attempt left; `put_file` at `source_key(job_id, filename)`. Committing is one uninterruptible step: `put_file` → `set_source` (new repository write, the URL analogue of what the upload path records at submit) → `source` artifact run without a cancellation checkpoint between them, so a cancel can never land after the object commits but before the job knows its key. The activity writes progress through `jobs.set_progress`; the heartbeat pacemaker carries byte detail only. Rejected: buffering in memory (2 GiB limits). Details: notes.md#d6

### D7 · Feature flag follows configuration

`URL_INGESTION_ENABLED` defaults to true when `FETCHER_URL` is set, false otherwise; `from-url` then refuses with 409 `ingestion_disabled` (R15) and `url_ingestion.enabled` reports false. Compose passes the new settings with empty defaults, so `Settings` gains `env_ignore_empty=True` and empty values fall back to field defaults instead of failing bool parsing. Rejected: always-on config requirement (breaks existing upgrades); `${VAR:-false}` default (would defeat the derived default); reusing `engine_disabled` (that code means a specific engine, not a feature).

### D8 · Two new job error codes: `media_unavailable`, `media_too_large`

Added to `JobErrorCode` (`src/mx_transcription/domain/jobs.py`); `media_too_long` and `media_invalid` already exist. Fetcher error codes map onto these (notes.md#d8). Rejected: one generic download error (clients can't tell "retry with a different URL" from "media too big").

## Assumptions

- Fetcher listens on port 8192 inside compose, service name `fetcher`; the new core settings are exactly `FETCHER_URL`, `FETCH_API_KEY`, `FETCH_TIMEOUT_SEC`, `URL_INGESTION_ENABLED` as issue #3 names them (the issue's full design is linked under Links).
- The issue's "test stays unchanged" covers the four existing tests in `tests/test_dependency_isolation.py`; a fifth test mirroring `test_engine_service_is_its_own_project` is added for `fetchers/yt-dlp/pyproject.toml`.
- Root `pyproject.toml` gains `fetchers` to ruff's `extend-exclude` (mirroring `engines`); the fetcher carries its own ruff/pytest config as the engine does.
- `docs/deployment.md` does not exist (a dangling compose comment reference); deployment text lives in `docs/getting-started.md`, so that is the file updated.
- The fetcher reports duration via a response header (`x-duration-seconds`). When it cannot determine duration, the byte cap is what actually bounds the download; the over-long media is then rejected after download by the existing probe check (R14 scenario 2).
- Mid-stream byte-cap enforcement aborts before writing the offending chunk; the partial staging file (never durable in the object store) is deleted, which is what "at most the limit is stored" means (R7).

## Risks

- Fetcher abuse as a generic downloader by whoever holds `FETCH_API_KEY` → the key never leaves compose; limits (bytes, duration, wall time, one item, no cookies) cap the damage; the fetcher reaches nothing internal (R6).
- yt-dlp breaks when sites change → pinned lock; upgrading re-locks and rebuilds only the fetcher image.
- A new stage confuses progress consumers → `downloading` only appears for URL jobs; no existing slice changes (D5); api.md documents it.
- New activity changes workflow replay → the branch is skipped when `source_url` is None, so in-flight upload workflows see identical command sequences (R2).
- A heartbeat-timeout retry can overlap the prior "zombie" attempt → the source commit is fenced to `source_attempt` and the download progress is fenced to the same attempt, so a zombie can neither overwrite the committed source nor regress its stage/progress; the winning attempt reclaims every lower attempt's source object (D6, R7, R10).
- Making the `source_*` columns nullable widens the API response shape → clients that read them today always see values for upload jobs; only URL jobs report them null until the download lands (documented in api.md).

## Rollout & rollback

- Migration `0002` (nullable `source_*` + widened nullability) and migration `0003` (nullable `source_attempt`) are forward-compatible with old code; run `migrate` before api/workers.
- Deploy cpu-workers before or together with the api: `TranscriptionInput` serializes as a whole, so once the api is new even upload payloads carry `source_url`, which an old worker does not expect — the order is mandatory for every job, not just URL jobs.
- Without `FETCHER_URL`, behavior is exactly today's (flag off, endpoint refuses) — existing deployments upgrade inertly; compose passes the new settings with empty defaults (`env_ignore_empty=True`) so `docker compose up` never demands them.
- Rollback: first stop creating URL jobs (disable ingestion or stop the api), cancel or delete URL jobs still `queued`/`running` — after a revert the old code cannot render a job whose `source_*` fields are null (its `SourceOut` requires them), and it never sees `downloading`. Then revert images; the new `source_attempt` column and stage/error-code strings are inert for old code otherwise. Completed URL jobs read fine (their source fields are filled); failed pre-download URL jobs must be deleted before the revert. Cancelled/failed URL jobs are terminal; no storage cleanup needed.

## Open questions

- None.

## Impact

- Packages / directories: `src/mx_transcription/` (api incl. `errors.py`, workers, domain, persistence, config), `fetchers/yt-dlp/` (new), `migrations/versions/`, `deploy/`, `tests/`, `docs/`, root `pyproject.toml`
- Data: table `transcription_jobs` (+`source_url`, +`source_attempt`; `source_filename/size/sha256/key` become nullable); URL source object is keyed per fetch attempt (`jobs/<id>/source/<attempt>`), the highest committed attempt being the one the row records.
- Jobs / APIs: `POST /api/v1/transcriptions/from-url`; `GET /api/v1/capabilities` (+`url_ingestion`); new `fetch_media` activity on queue `transcription-cpu`; new fetcher HTTP API

## Links

- https://github.com/geosp/mx-transcription/issues/3 — the feature request: URL ingestion with SSRF controls, a separate yt-dlp fetcher, workflow/API/compose design and acceptance criteria (this plan follows it, except where review findings improved the mechanics: connect-time guard, nullable source columns).
- `docs/main-instructions.md` §14 — project spec: no URL ingestion unless security implications are addressed (this plan adds the controls).
- `docs/decision-log.md` — the existing engine-isolation decision (internal network, no egress, own key) is the precedent the fetcher network design mirrors.

## Phases

| Phase | Title | Status | Tasks |
| --- | --- | --- | --- |
| 01 | URL ingestion end to end | draft | 0/26 |

## Decision log

<!-- dated lines after approval -->
