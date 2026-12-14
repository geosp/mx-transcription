# Decision log

Significant decisions made while establishing the baseline, newest last. Each records the options considered and why one was chosen. Formal ADRs can supersede these when the formal implementation process starts.

## D1. Extract and modernize, organized like mx-tts-engine

**Decision.** A new `src/`-layout package (`mx_transcription`) organized by responsibility (api, domain, media, persistence, storage, transcription, workers), following mx-tts-engine, with MxWhisper's working code copied in and adapted. Provenance is kept in [source-extraction.md](source-extraction.md).
**Rejected.** Forking MxWhisper in place, because its routers, models and workers are entangled with knowledge features and Authentik. A clean-room rewrite, because the brief asks to preserve proven code.

## D2. faster-whisper as the first engine, behind `http-stt-v1`

**Decision.** The first inference service serves faster-whisper (CTranslate2 Whisper models), in its own project and image.
**Why.** It keeps the MxWhisper model family (Whisper), so quality matches the prior system: 1.4% word difference from MxWhisper's reference transcript on its own test recording with the `base` model. It runs well on CPU with int8 (about 31× real time with `base` on the build host) and on CUDA. It needs no PyTorch, has native word timestamps, VAD and language detection, and yields segments lazily, which allows progress events and early stops.
**Rejected.** openai-whisper (MxWhisper's library): PyTorch dependency, slower on CPU, and progress only through a global `tqdm` patch. whisper.cpp: good on CPU, but needs a separate server and offers less in Python. An OpenAI-compatible remote service: not self-hosted.
**Contract.** The request fields follow OpenAI's transcription API, and responses are `verbose_json` with nested words and an optional event stream ([engine-contract.md](engine-contract.md)), so other engines can be added without changing the public API.

## D3. Live capabilities from the running engine, static table as fallback

**Decision.** The API validates submissions against `GET /v1/capabilities` from the running engine, cached for 30 s. The static table lists installed engines and what each provider can do at most, shown only while an engine is unreachable.
**Why.** Capabilities depend on the model: an English-only model supports only `en`. mx-tts-engine's purely static table cannot express that.

## D4. PostgreSQL kept; segments as rows

**Decision.** PostgreSQL with SQLAlchemy and Alembic, as in MxWhisper, and a fresh baseline migration. Segments are rows (`transcript_segments`), not a JSONB blob.
**Why.** The brief retains PostgreSQL. Segment rows let clients page through a long transcript or ask for a time range without loading it all. MxWhisper's migration history is tied to removed tables and pgvector.
**Tests.** Models are portable (JSON with a JSONB variant, timezone-aware datetimes), so the default tests run on SQLite. The migration and repositories are also tested on PostgreSQL (`-m postgres`).

## D5. One workflow on the CPU queue; inference on its own queue

**Decision.** `TranscriptionWorkflow` and the media and artifact activities run on `transcription-cpu`; only `transcribe_audio` runs on `transcription-stt`. All activities are async.
**Why.** This is mx-tts-engine's split, so media work and inference scale independently and the inference worker needs neither FFmpeg nor any ML library. Async activities receive Temporal cancellation as `asyncio.CancelledError`, so FFmpeg is run through `asyncio` subprocesses, killed as a process group (adapted from mx-tts-engine's thread-based runner).
**Retries.** Bounded per activity. Errors that cannot improve on retry are non-retryable, typed with a job error code.

## D6. Store the engine result before returning

**Decision.** `transcribe_audio` writes the engine result to storage under a fingerprint of the audio and request, and reuses it on any retry.
**Why.** Inference is the expensive step. A worker crash or database error after the engine answered must not repeat it.

## D7. API keys plus a separate admin key; no per-user isolation

**Decision.** mx-tts-engine's rotating service API keys, plus `ADMIN_API_KEY` for engine configuration.
**Why.** A self-hosted, API-first service consumed by other services (mx-knowledge, an MCP server) needs simple machine credentials. mx-tts-engine lets any client key change engines, and the brief asks to protect administrative operations.
**Consequence.** No per-user isolation: every service key sees every job. `submitted_by` is an audit hint only. MxWhisper's Authentik/JWT/Redis stack is deferred.

## D8. `Idempotency-Key` on submission

**Decision.** An optional header. The same key with the same request returns the original job; with a different request it is a 409.
**Why.** mx-tts-mcp has to report lost writes as `outcome_unknown` because mx-tts-engine has no idempotency keys, and mx-knowledge needs effectively-once submission. Re-uploading costs bandwidth but never duplicates inference.

## D9. SSE by polling the job's revision

**Decision.** `/events` polls the job row once a second and emits `update` when `revision` changes. Each event carries `id: <revision>`, and every (re)connection begins with a `snapshot`.
**Why.** mx-tts-engine streams MongoDB change streams, and PostgreSQL has none. LISTEN/NOTIFY would cut latency but adds connection management. One-second polling is simple and enough for jobs that run for seconds to hours. A snapshot on reconnect recovers any missed update without keeping an event log.

## D10. Fields before the file in uploads

**Decision.** Multipart form fields must precede the file part; the submission gate runs when the file part starts.
**Why.** A request naming an unknown engine, an unsupported language or a disabled engine fails before gigabytes are uploaded. Clients that send fields first (curl `-F` in order, httpx, browsers' `FormData` in insertion order) need nothing special.

## D11. Engine isolation in Compose

**Decision.** The engine sits only on an internal network, publishes no port, requires `ENGINE_API_KEY`, and loads its model offline (`HF_HUB_OFFLINE=1`) from a volume that the one-shot `engine-fetch` service fills.
**Why.** An inference service must not be reachable from untrusted networks (brief §14). With no egress, a compromised engine cannot exfiltrate data, while models still download once without being baked into images.

## D12. PyAV pinned below 19 in the engine

**Decision.** `av>=11,<19` in `engines/faster-whisper`.
**Why.** faster-whisper 1.2.1 (the latest release) calls `av.open(..., metadata_errors=...)`, which PyAV 19 removed. Every transcription failed with a `TypeError`. The stub-model tests could not catch it; the real-model test did. Remove the pin when faster-whisper supports PyAV 19.

## D13. Cancellation latency

**Decision.** Workers cap the SDK's heartbeat throttle at 5 s.
**Why.** An async activity learns of a cancellation only from a heartbeat reply. With a 60 s `heartbeat_timeout`, the SDK otherwise sends heartbeats only every 48 s, so cancelling a long engine call took most of a minute. The workflow test caught this.

## D14. URL ingestion through a separate yt-dlp fetcher service

**Decision.** `POST /api/v1/transcriptions/from-url` defers downloading to a new fetcher service (`fetchers/yt-dlp`: own project, own lock, own image, like the engine). Only the cpu worker can reach it, over an internal `fetch` network; the fetcher holds no secret but `FETCH_API_KEY` and its only egress is that network. The SSRF guard runs in the fetcher at connect time, checking the address actually dialed for the page URL and every media URL it selects.
**Why.** yt-dlp is a large, fast-churning dependency that must never enter the core workers (the dependency-isolation test keeps it out); a separate image keeps blast radius small. A connect-time guard is the only check that also covers DNS re-resolution and mid-download redirects, which submit-time screening of the URL cannot.
**Rejected.** yt-dlp inside the cpu worker (dependency bloat, no isolation); submit-time URL screening only (DNS can rebind later, redirects reopen sockets); fetching from the API process (it holds every secret and must keep no egress role).
**Consequence.** Deployments without `FETCHER_URL` refuse URL submissions with `409 ingestion_disabled`; progress gains the `downloading` stage (0–0.05). Plan: [plans/2026-12-13-url-ingestion/plan.md](plans/2026-12-13-url-ingestion/plan.md).
