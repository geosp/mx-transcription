# Source extraction inventory

This records what mx-transcription took from its reference repositories, what it left behind, and why. Reference repositories were inspected read-only from fresh clones; none was modified.

## Reference commits

| Repository | Role | Commit inspected |
| --- | --- | --- |
| [geosp/mxwhisper](https://github.com/geosp/mxwhisper) | Functional donor | `00d5f45a05a1af20ca2a138ff9748ec894d1ab5d` (2025-10-20) |
| [geosp/mx-tts-engine](https://github.com/geosp/mx-tts-engine) | Architectural reference | `9374bcb9d89a261866dbe65163e54b6ff3d9daa3` (2026-12-04) |
| [geosp/mx-tts-mcp](https://github.com/geosp/mx-tts-mcp) | API consumer reference | `fa2fd6ca9c1d8c3c88d2fa84e4a203a154314ba3` (2026-12-07) |
| [geosp/mx-knowledge](https://github.com/geosp/mx-knowledge) | Domain boundary reference | `8acf2d511735786721d5c852ba0fbea208f6f122` (2026-12-10) |

None of the four repositories carries a LICENSE file. All belong to the same owner; copied code keeps a provenance header naming the original path and commit. Copying adds no runtime dependency on any reference repository.

## Classifications

| Classification | Meaning |
| --- | --- |
| REUSE | Reused with minimal changes |
| ADAPT | Valuable, but modified |
| REPLACE | A more suitable implementation or pattern is used |
| REMOVE | No longer belongs to the transcription domain |
| DEFER | Possibly valuable, outside the baseline |

## MxWhisper inventory

| Original path | Responsibility | Class | Destination | Changes | Existing tests | Reason |
| --- | --- | --- | --- | --- | --- | --- |
| `app/utils/srt.py` | SRT from Whisper segments | ADAPT | `formats/subtitles.py` | Rounds to whole milliseconds before splitting (the original truncated float remainders, e.g. `1.001` s became `,000`); skips empty cues; renders from canonical segments; adds WebVTT with escaping | None (fixture `tests/data/*.srt` only) | Proven, small, directly in domain |
| `app/workflows/transcribe/services/whisper_service.py` | In-process `openai-whisper` load and transcribe; progress by monkeypatching `tqdm` globally | REPLACE | `engines/faster-whisper/` (inference service) and `transcription/providers/http.py` | Model runs in its own HTTP service; progress comes from the engine's event stream, not a global `tqdm` patch | None | The core must not load models; the global patch is not thread-safe |
| `app/workflows/transcribe/activities/transcribe.py` | Load records, run Whisper, store result, mark failure | ADAPT | `workers/stt_activities.py`, `workers/cpu_activities.py` | Inference and persistence split across queues; WebSocket calls removed; no new DB engine per call; result cached so a retry never repeats inference | None | Activity shape and failure marking were sound |
| `app/workflows/transcribe/workflow.py` | Transcribe, chunk, assign topics, embed | ADAPT | `workers/workflows.py` | Keeps ID-only payloads and deterministic workflow ids; drops chunk, topic and embedding steps; adds prepare and finalize steps, heartbeat timeouts and cancellation | `tests/test_temporal.py` (live connection only) | Orchestration pattern reusable; knowledge steps belong to mx-knowledge |
| `app/workflows/transcribe/utils/heartbeat.py` | `HeartbeatPacemaker`, decorator, `ProgressTracker` | ADAPT | `workers/heartbeat.py` | Keeps the async pacemaker only; paired with a real `heartbeat_timeout` | None | MxWhisper sent heartbeats but never set `heartbeat_timeout`, so they had no effect |
| `app/workflows/transcribe/worker.py` | One worker for every activity; sandbox passthrough for torch, whisper, pgvector | REPLACE | `workers/cpu_main.py`, `workers/stt_main.py` | Split CPU and transcription queues (mx-tts-engine pattern) | None | Dependency isolation |
| `activities/chunk.py`, `activities/embed.py`, `activities/topic_assignment.py`, `services/ollama_service.py`, `app/services/embedding_service.py` | Semantic chunking, embeddings, topic assignment | REMOVE | — | — | `test_ollama_*.py`, `test_vllm_service.py` (live LLM) | Owned by mx-knowledge |
| `activities/models.py` | Activity dataclasses, including chunk lists | REPLACE | `workers/types.py` | Standard-library dataclasses, IDs and small metadata only | None | Chunk lists bloated workflow history |
| `app/data/models.py` | Users, roles, jobs, audio files, transcriptions, chunks, topics, collections, pgvector columns | ADAPT | `persistence/models.py` | `Job` + `AudioFile` + `Transcription` become `TranscriptionJob`, `Artifact`, `TranscriptSegment`; chunks, topics, collections and vectors removed; users deferred | `test_media_sourcing_models.py`, `test_collection_models.py` (live DB) | Job, checksum and segment JSON ideas kept; knowledge tables removed |
| `app/data/database.py` | Module-level async engine and session | ADAPT | `persistence/db.py` | Engine built by a factory from settings, not at import | None | Import-time connections broke tests |
| `alembic/`, `config/alembic.ini` | Migration history including pgvector | REPLACE | `migrations/` | Fresh baseline migration; async `env.py` pattern kept | None | History is tied to removed tables and the `vector` extension |
| `app/config.py` | Pydantic settings | ADAPT | `config.py` | Keeps database, Temporal, upload size and heartbeat settings; removes Ollama, chunking, Authentik, Redis and a default JWT secret | None | Settings approach sound; contents mostly out of domain |
| `app/logging_config.py` | JSON or text logging | ADAPT | `logging_config.py` | Standard-library JSON formatter; no log file by default | None | Same behaviour, one dependency fewer |
| `app/services/audio_file_service.py` `calculate_checksum` | Streaming SHA-256 | REUSE | `storage/files.py` (`sha256_file`), computed while uploading | Hash computed during the streamed write as well | `test_calculate_checksum` | Correct and simple |
| same, `sanitize_filename` | Safe filenames | ADAPT | `storage/keys.py` | Rejects traversal; keeps a readable name inside a per-job key | `test_sanitize_filename` | Used for source keys |
| same, `generate_file_path` | `uploads/user_<id>/YYYY/MM/<sha16>_<name>` | ADAPT | `storage/keys.py` | Per-job keys (`jobs/<id>/source/<name>`) under a storage abstraction | `test_generate_file_path` | Keys must not assume a filesystem |
| same, `extract_metadata` | `ffprobe` duration and MIME | ADAPT | `media/probe.py` | Strict: fails on missing audio stream or unreadable media instead of returning `None`; async subprocess with timeout and process-group kill | None | Validation was silently skipped |
| same, `create_from_upload` | Save upload, dedupe, move | REPLACE | `api/uploads.py` | Streamed, size-bounded write | `test_upload.py` (live) | Read whole file into RAM; temp path used the client filename unsanitized (path traversal) |
| same, per-user checksum dedupe | Avoid storing duplicates | DEFER | — | Source SHA-256 recorded on every job; `Idempotency-Key` prevents duplicate submissions | `test_check_duplicate` (live) | Content dedupe needs ownership rules |
| `app/services/transcription_service.py` | Transcription CRUD plus chunk, topic, collection and LLM helpers | ADAPT | `persistence/repositories.py` | Create, result update and failure marking kept; knowledge helpers removed | `test_transcription_service_*` (live DB) | CRUD needed; rest out of domain |
| `app/services/job_service.py` | Legacy job creation and workflow trigger | REPLACE | `api/transcriptions.py`, `api/services.py` | The "roll back records if the workflow does not start" pattern from `routers/transcriptions.py` kept | None | Superseded by the resource API |
| `app/services/download_service.py`, `app/workflows/download/*`, `yt-dlp` | URL ingestion | REPLACE | `fetchers/yt-dlp/` (fetch service), `workers/fetch_client.py`, `workers/cpu_activities.py` (`fetch_media`), `api/transcriptions.py` (`from-url`) | No code reused: yt-dlp runs only in its own service, guarded at connect time and on an internal network; the core keeps a plain HTTP client and streams into the same bounded writer as uploads | `test_download_service_*` → `tests/test_url_submit.py`, `tests/test_fetch_media.py`, `fetchers/yt-dlp/tests/` | The deferred SSRF controls (spec §14) are what made it safe to land (plan D1–D3, D8) |
| `app/services/websocket_manager.py`, `/ws/jobs/{id}` | Progress over WebSocket | REPLACE | `api/events.py` (SSE) | Progress stored on the job row and streamed with SSE | None | The registry was an in-process dict, so updates sent from the worker process never reached clients connected to the API process |
| `app/routers/audio_files.py`, `app/routers/transcriptions.py` | Upload, then transcribe by id | ADAPT | `api/transcriptions.py` | One submission resource returning 202 with a job id | None | Two-step flow kept as one call; IDs-and-202 pattern kept |
| `app/routers/topics.py`, `collections.py`, `job_topics.py`, `job_collections.py` and their schemas and services | Knowledge organisation | REMOVE | — | — | `test_collection_models.py` | Owned by mx-knowledge |
| `main.py` legacy routes | `/upload`, `/job/{id}`, `/jobs/{id}/download?format=txt\|srt`, `/search`, `/admin/*` | ADAPT / REMOVE / DEFER | `api/transcriptions.py` | Download formats become artifacts; `/search` removed; user admin deferred | `test_admin_*` (live) | Search is mx-knowledge's |
| `app/auth/*`, `token_service.py`, `user_service.py`, `redis_client.py`, `scripts/manage_users.py`, `scripts/manage_tokens.py` | Authentik OIDC, self-signed JWTs, Redis revocation | DEFER | `api/auth.py` uses API keys | Service API keys (mx-tts-engine model) | `test_authenticated_workflow.py` (live) | Enterprise identity is a non-goal |
| `app/cli.py` | Uvicorn launcher | REPLACE | `uvicorn --factory` command | — | None | Not needed |
| `scripts/manage_jobs.py`, `scripts/seed_topics.py` | Admin scripts | REMOVE | — | — | None | Tied to removed models |
| `docker/Dockerfile`, `docker/docker-compose.yml` | CUDA image with the model baked in; GPU reserved for API and worker | REPLACE | `deploy/` | Per-role images; only the engine image has model libraries | None | API must not load models |
| `build-image.sh`, `deploy.sh`, `.github/workflows/docker-build.yml` | Image build and deploy | DEFER | — | — | — | Outside the baseline |
| `tests/data/who_is_jesus.mp3` and transcripts | Real speech fixture | Not copied | Used from the read-only clone for the real inference smoke test | — | — | 5.5 MB; provenance not recorded |

### MxWhisper defects found (documented, not fixed upstream)

1. `config/.env.example` contains a database URL with a real-looking password. Nothing was copied from it.
2. `AudioFileService.create_from_upload` writes to `uploads/temp/temp_<user>_<client filename>` without sanitizing the filename (path traversal) and reads the whole upload into memory.
3. `transcribe_activity` averages `segment["confidence"]`, a key Whisper never produces, so `avg_confidence` is always stored as `0.0`.
4. `routers/transcriptions.py` stores the requested model name (default `whisper-large-v3`) as the transcription's `model_name`, while inference uses `WHISPER_MODEL_SIZE` (default `base`), so the recorded provenance can be wrong.
5. Progress updates use an in-process WebSocket registry, but they are sent from the worker process, so no client receives them.
6. Activities heartbeat, but no workflow sets `heartbeat_timeout`, so a hung activity runs until `start_to_close` (1 hour).
7. `utils/srt.py` truncates fractional seconds with float arithmetic, so some timestamps lose a millisecond.
8. Sandbox passthrough lists `torch`, `whisper` and `sentence_transformers`, so the workflow worker imports ML libraries.

mx-knowledge's `docs/reference-research.md` lists further MxWhisper defects in the chunking and search code, which mx-transcription does not carry.

## mx-tts-engine patterns adapted

| Original path | Pattern | Destination | Changes |
| --- | --- | --- | --- |
| `api/errors.py` | `{"detail", "code"}` envelope, `error_responses()` for OpenAPI | `api/errors.py` | Transcription error codes |
| `api/auth.py` | Rotating API keys, constant-time compare, SSE tokens | `api/auth.py` | Adds a separate admin key for engine configuration |
| `api/uploads.py` | Streaming, size-bounded multipart parsing | `api/uploads.py` | Hashes while writing; media magic-byte checks |
| `storage/media.py` | `BoundedFileWriter`, `safe_resolve_under`, atomic commit | `storage/files.py` | SHA-256 during write |
| `storage/repositories.py` | `engine_config` seeded from an env fingerprint, compare-and-set revisions; job reconciliation against Temporal; SSE helper | `persistence/repositories.py`, `api/events.py` | PostgreSQL instead of MongoDB; SSE polls the job's `revision` instead of a change stream |
| `api/engines.py` | Health probe, submission gate (422/409/503), `PATCH /engines` | `api/engines.py` | Admin-only `PATCH`; engine URLs never returned |
| `api/services.py` | `Services` on `app.state`, `TemporalGateway` by workflow name | `api/services.py` | Cancel instead of terminate |
| `workers/types.py` | Import-light names and dataclasses | `workers/types.py` | Transcription types |
| `workers/workflows.py` | `_finish_uninterruptible` status marks, cancellation handling | `workers/workflows.py` | Transcription workflow |
| `workers/subproc.py` | Process-group kill on timeout or cancel | `media/subproc.py` | `asyncio` subprocesses instead of threads |
| `tts/engines/capabilities.py` | Static capability table | `transcription/capabilities.py` | STT capabilities |
| `tts/engines/http.py` | `EngineUnavailable` / `EngineTimeout` / `EngineRequestError` split | `transcription/providers/http.py` | Transcription contract |
| `tts/server.py` | One model per HTTP service; one inference at a time; `/health` answers while busy | `engines/faster-whisper/` | faster-whisper backend; progress event stream |
| `api/openapi.py`, `tests/test_openapi.py` | Committed contract with drift test | `api/openapi.py`, `tests/test_openapi.py` | — |
| `tests/test_import_light.py` | Import guard with ML libraries blocked | `tests/test_dependency_isolation.py` | Also blocks knowledge-processing libraries |
| `deploy/docker-compose.yml` and Dockerfiles | Loopback-bound infrastructure, per-role images, engines behind profiles | `deploy/` | PostgreSQL for app state |

Not adapted from mx-tts-engine: MongoDB (PostgreSQL retained, per the brief), presentation, voice, music and video features, and the one-activity-at-a-time GPU queue (engines serialize their own inference).

## mx-tts-mcp and mx-knowledge findings

These informed the API rather than contributing code. See [mx-knowledge-integration.md](mx-knowledge-integration.md) and [api.md](api.md).

- mx-tts-mcp reports writes as `outcome_unknown` because mx-tts-engine has no idempotency keys, so a lost reply cannot be retried safely. mx-transcription accepts an `Idempotency-Key` header on submission.
- mx-tts-mcp follows `/events` streams with a polling fallback and relies on stable `code` values. mx-transcription keeps both.
- mx-knowledge anchors chunks to a character offset and a native unit, a timestamp for audio. Canonical segments carry `char_start` and `char_end` into `text` next to their timestamps.
- mx-knowledge routes `audio/wav`, `audio/mpeg` and `audio/mp4` to transcription and must fetch results promptly. Results stay retrievable until deleted.
