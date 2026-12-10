# Baseline status

Status of the mx-transcription baseline on 2026-12-10, written as input to the formal implementation and review process that follows. Each claim is marked as either **verified** (exercised and observed) or **implemented** (built and unit-tested, but not exercised end to end).

## Summary

mx-transcription is a working, self-hosted, API-first transcription engine. A client uploads audio or video through `/api/v1/transcriptions` and gets a job back at once. A Temporal workflow then validates and normalizes the media with FFmpeg, transcribes it through an independent faster-whisper HTTP service, and stores a canonical, timestamped transcript in four formats: JSON, TXT, SRT and WebVTT. Progress streams over SSE. Results can be fetched whole, paged by segment, filtered by time range, or downloaded as files with integrity metadata. The core never loads a model. The whole stack starts with Docker Compose and was verified with real CPU inference.

## Architecture overview

API (FastAPI) → PostgreSQL + filesystem artifact storage + Temporal → `cpu-worker` (workflow, FFmpeg, artifacts) and `stt-worker` (engine calls) → faster-whisper engine (separate project and image, internal network). See [architecture.md](architecture.md).

## Reference repository commits

| Repository | Commit | Unchanged |
| --- | --- | --- |
| geosp/mxwhisper | `00d5f45a05a1af20ca2a138ff9748ec894d1ab5d` | Yes: the local copy and the clone have this HEAD and a clean working tree |
| geosp/mx-tts-engine | `9374bcb9d89a261866dbe65163e54b6ff3d9daa3` | Yes: the read-only clone has a clean working tree (no local copy) |
| geosp/mx-tts-mcp | `fa2fd6ca9c1d8c3c88d2fa84e4a203a154314ba3` | Yes: the read-only clone has a clean working tree (no local copy) |
| geosp/mx-knowledge | `8acf2d511735786721d5c852ba0fbea208f6f122` | Yes: the local copy and the clone have this HEAD and a clean working tree |

All inspection used clones in a temporary scratch directory. Nothing was committed, pushed, branched or filed in any reference repository, and no shared configuration or skill was touched. The new repository has local commits only, with no remote.

## Code extracted from MxWhisper

Details and reasons are in [source-extraction.md](source-extraction.md).

- **Adapted:**
  - SRT generation, with the millisecond-truncation bug fixed and WebVTT added.
  - FFprobe metadata extraction, now strict and run as an async subprocess.
  - Filename sanitizing and storage path generation, now per-job storage keys.
  - The streaming SHA-256 checksum.
  - The async `HeartbeatPacemaker`, now paired with a real `heartbeat_timeout`.
  - The transcribe workflow and activity shape: ID-only payloads, deterministic workflow ids, failure marking.
  - The job, audio-file and transcription models, merged into `TranscriptionJob`, `Artifact` and `TranscriptSegment`.
  - The settings, logging and async Alembic `env.py` patterns.
  - The "remove records if the workflow fails to start" pattern.
- **Tests adapted:** `test_sanitize_filename`, `test_calculate_checksum` (now `test_checksum`) and `test_generate_file_path` (now `test_source_keys`). Also the SRT layout, checked against the first cues of MxWhisper's reference SRT. MxWhisper's other tests need live services and models that were removed, and were replaced by fake-backed tests.
- **Defects documented, not fixed upstream (8):**
  - A credential-like value in `.env.example`.
  - Upload path traversal and whole-file reads into memory.
  - A confidence average of a key Whisper never returns.
  - The wrong model recorded as provenance.
  - WebSocket progress updates that never reach clients.
  - Heartbeats without a heartbeat timeout.
  - SRT millisecond truncation.
  - ML libraries imported by the workflow worker.

## Code adapted from architectural references

From mx-tts-engine:
- The error envelope and OpenAPI error declarations.
- API keys and SSE tokens.
- Streaming bounded multipart uploads.
- Safe atomic file writes.
- `engine_config`, seeded from an environment fingerprint and edited with compare-and-set.
- The submission gate.
- `Services` and the `TemporalGateway`.
- Import-light worker types.
- Uninterruptible status marks.
- Process-group-killing subprocesses, rewritten for asyncio.
- The static capability table.
- The provider error taxonomy.
- The engine-server pattern.
- The OpenAPI export and drift test.
- The import-isolation test.
- The Compose layout.

From mx-tts-mcp: the requirements for idempotency keys, stable error codes, and SSE with a polling fallback.

From mx-knowledge: character offsets anchored to timestamps in the canonical transcript, and effectively-once submission.

## Newly implemented components

- **Canonical transcript schema 1.0** (`domain/transcript.py`). It joins segment texts using the engine's own spacing and adds character offsets, stable segment ids, explicit feature states, language provenance, validation and warnings.
- **`http-stt-v1` engine contract and `HttpTranscriptionProvider`.** OpenAI-compatible request fields, `verbose_json` responses, and progress over an event stream.
- **faster-whisper engine service.** Model capabilities come live from the model; inference runs one request at a time and stops early when the client disconnects. It has a `--fetch-only` mode for offline model loading.
- **Engine-result caching** keyed by a request fingerprint, so a retry never repeats inference.
- **Upload handling.** Form fields are validated before the media body is read, and an `Idempotency-Key` header makes resubmission safe.
- **SSE by polling the job revision**, with a snapshot on every reconnect.
- **Segment paging and time-range queries** from `transcript_segments`.
- **Reconciliation of jobs whose workflow died**, which are marked `failed` with `workflow_lost`.
- **An admin key** for engine configuration.
- **`scripts/smoke_test.py`**, an independent standard-library HTTP client.

## Removed legacy responsibilities

Removed or left behind from MxWhisper:
- Semantic chunking.
- Ollama/vLLM LLM calls.
- Topic assignment and topic hierarchies.
- Collections.
- Embeddings (SentenceTransformers) and pgvector columns.
- Semantic search.

The dependency test checks that none of these libraries (torch, whisper, ctranslate2, numpy, sentence-transformers, pgvector, ollama, openai, yt-dlp, redis, authentik, mcp) is a core dependency or importable by any core module.

Deferred: URL ingestion via yt-dlp (needs SSRF controls), Authentik/JWT user management, and per-user content deduplication.

## Implemented API capabilities

All of these are in the committed [openapi.json](openapi.json); `--check` reports it up to date.

| Area | Operations |
| --- | --- |
| Transcriptions | Submit (`POST`), list, get/poll, cancel, delete, SSE events, canonical transcript, paged and time-ranged segments, artifact list, artifact download (`json`, `txt`, `srt`, `vtt`) with ETag and range support |
| Engines | List with live state, get one, `PATCH` enabled/default (admin) |
| System | `/healthz`, `/readyz`, `/api/v1/version`, `/api/v1/capabilities`, `/api/v1/auth/sse-token`, `/openapi.json` |

Retry of a failed job is not implemented. The design allows it: the stored engine result means a retry could rerun only the finalization step.

## Selected inference provider

faster-whisper 1.2.1 (CTranslate2), CPU int8 by default. The reasons are in [decision-log.md](decision-log.md) D2. The Compose default model is `small`; validation ran with `base`.

## Executed tests and actual results

All runs on 2026-12-10 on the build host: Linux, 32 CPU threads, no GPU.

| Suite | Command | Result |
| --- | --- | --- |
| Core default (simulated inference, real FFmpeg, local Temporal dev server) | `uv run pytest` | **139 passed**, 5 deselected. By file: api 29, storage 22, media 21, transcript 14, capabilities 13, provider_http 13, formats 10, workflow 6, repositories 5, dependency_isolation 4, openapi 2 |
| PostgreSQL 16 (migration downgrade/upgrade/check plus repositories) | `POSTGRES_TEST_URL=... uv run pytest -m postgres` | **5 passed** |
| Engine (stub model) | `cd engines/faster-whisper && uv run pytest` | **17 passed** |
| Engine real model (`tiny`, 30 s English clip) | `SPEECH_SAMPLE=... uv run pytest -m real_model` | **1 passed** |
| Lint, format, types | `ruff check`, `ruff format`, `mypy` (strict, 45 files) | Clean |
| Contract drift | `python -m mx_transcription.api.openapi --check` | Up to date |

The workflow tests run the real API, a real Temporal dev server, both workers, FFmpeg and SQLite, with simulated inference. They verify:
- A complete transcription.
- `media_invalid` without any engine call.
- `engine_rejected` with no retry.
- An outage retried until it succeeds.
- Reuse of the stored engine result after a failed attempt (one engine call).
- Cancellation in the middle of inference, which ends `CANCELED` in under 10 s.
- That no transcript text appears in workflow history.

**Simulated versus real inference.** The core suites use an in-memory engine that speaks the HTTP contract. Real model execution was exercised by the engine's real-model test and by the Compose runs below.

## Deployment verification (verified)

`docker compose -f deploy/docker-compose.yml --env-file deploy/.env up -d --build` started every service healthy:
- Migrations were applied.
- `engine-fetch` downloaded `base`.
- The engine loaded it with `HF_HUB_OFFLINE=1` on the internal network. Its outbound DNS fails, as intended.

| Check | Observed |
| --- | --- |
| `scripts/smoke_test.py` (independent stdlib client) | All checks passed on the final images: health and readiness, engine running, three transcriptions with idempotent replay, SSE to completion, polling, schema 1.0, source SHA-256, char offsets, time-range segments, every artifact's size and SHA-256. Failure checks: 401 without a key, 422 for an unknown language, 422 for non-media, `media_invalid` after probing, cancel, delete |
| English MP3, 30 s | Language detected `en` (p=0.998), 6 segments, 95 word timestamps |
| Spanish speech in an MP4 video (espeak-ng) | Video track dropped, language detected `es` (p=0.975), 43 words |
| Requested language `es` | `language_detection.source = "requested"` |
| 8.4 min English MP3 (MxWhisper fixture) | Completed in about 17 s (about 31× real time). SSE showed engine progress 0.19 → 0.33 → … → 0.84 → complete. Word-level difference from MxWhisper's reference transcript: 1.4% over 1,613 words |
| Worker killed mid-inference (`docker compose kill stt-worker`, then `start`) | The attempt timed out on its heartbeat, was retried on the restarted worker, and the job completed (88 s total). The engine received 2 requests |
| Logs | No errors. None of the four secrets appear in any service log. Client-visible media errors show file names, not storage paths |
| CPU-only core | Verified: no service other than the engine has model libraries, and none reserves a GPU |

**Not verified:** GPU inference. No GPU was available, and the engine image does not include the CUDA and cuDNN libraries (see [getting-started.md](getting-started.md#gpu-untested)).

## Known limitations

- **No per-user isolation.** Any service key can read, cancel and delete any job.
- **No automatic retention.** Jobs stay until deleted, and there is no retry endpoint.
- **Cancellation is best effort.** A step that finishes before the cancellation reaches it keeps its result, so short jobs may complete anyway.
- **One engine call per job.** There is no chunking of very long audio, so engine timeouts bound the maximum length (`STT_REQUEST_TIMEOUT_SEC`, 4 h). Progress depends on the engine streaming events.
- **SSE polls PostgreSQL every second per open stream**; there is no LISTEN/NOTIFY.
- **Filesystem storage only.** The S3/SeaweedFS adapter is designed for but not written.
- **Single engine.** Diarization and translation are not supported, and the engine reports them as unsupported.
- **Uploads only.** There is no URL ingestion.
- **Fields must come before the file** in multipart submissions.
- **The engine's 2 GiB upload limit uses Starlette's spooled form parsing** rather than a streaming bound. It is internal and authenticated.

## Technical debt

- The engine contract is defined twice: the core's Pydantic models and the engine's own code. No shared schema file or cross-project contract test exists yet.
- `av<19` is pinned because of faster-whisper 1.2.1 (D12).
- `temporalio/auto-setup:1.24.2` is deprecated upstream; move to the current Temporal server images.
- No CI configuration (deliberately out of scope for this phase), and no metrics or tracing.
- The `api` image carries Alembic for the `migrate` service.

## Remaining security concerns

- Shared service keys without isolation (above). Key rotation is supported, but there is no revocation list or per-client identity.
- The API binds to loopback by default. Exposing it needs a TLS proxy, which is not provided.
- PostgreSQL, Temporal and the Temporal UI have no authentication of their own; they rely on loopback binding and Compose networks. The Temporal PostgreSQL password is a fixed internal value.
- FFmpeg processes untrusted media. It is constrained by a container allowlist, `-protocol_whitelist file`, timeouts and a non-root user, but not sandboxed further (no seccomp profile or separate container).
- Engine `/health` is unauthenticated and reveals the model name.
- No rate limiting or per-client quotas.

## Future integration requirements for mx-knowledge

These are detailed in [mx-knowledge-integration.md](mx-knowledge-integration.md):
- A new `TRANSCRIPTION` adapter against `/api/v1`, with `Idempotency-Key`, an SSE wait with polling fallback, and prompt transcript retrieval.
- Chunks built from segment character offsets and timestamps.
- Provenance recorded with each content version.
- Video media types added to its routing.
- A pinned copy of `openapi.json`.

## Future requirements for mx-transcription-mcp

- Consume only `/api/v1`, pinned to a committed `openapi.json`.
- Use `Idempotency-Key` on submit, so a lost reply is never `outcome_unknown`.
- Work refs built from job ids (`transcription:<id>`).
- Bounded waits: follow `/events` and fall back to `GET`.
- Map `code` values to agent categories, using the table in [api.md](api.md).
- Never put transcript bodies or media into agent context by default. Return links, paged segments or time ranges instead, and use artifact URLs for files.
- Use `GET /api/v1/engines` for capability pre-checks.
- Admin tools need the admin key; keep it separate from the service key.

## Recommended areas for formal implementation planning

1. Job ownership and per-client isolation; key management.
2. Retention policy, automatic cleanup and a retry endpoint (which can reuse the stored engine result).
3. The S3-compatible (SeaweedFS) storage adapter and multi-host worker deployment.
4. Chunked transcription of very long media, with per-chunk resumption.
5. GPU engine image and validation; a second engine or provider (an OpenAI-compatible service or whisper.cpp) to prove model independence.
6. Speaker diarization as a capability (labels only, distinct from speaker identity).
7. CI with the PostgreSQL and Temporal suites, a contract test shared with the engine, and image builds.
8. Observability (metrics, tracing) and LISTEN/NOTIFY for SSE.
9. The mx-knowledge adapter and mx-transcription-mcp, in their own repositories.

## Process confirmation

No formal implementation planning, design review or implementation review skill (`impl-plan`, `design-review`, `impl-review`) was invoked, and no formal planning structure was created. No AI attribution or co-author trailers were added to commits.
