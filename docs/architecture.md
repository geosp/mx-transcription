# Architecture

mx-transcription turns audio and video into structured, timestamped transcripts behind a versioned REST and SSE API. Models run in separate inference services; the core never loads one. This page explains how the pieces fit. Request and response shapes are in [openapi.json](openapi.json) and [api.md](api.md); running the stack is in [getting-started.md](getting-started.md).

## Components

```mermaid
flowchart TD
    Clients["Applications / mx-knowledge / future MCP server"]
    API["api: FastAPI REST + SSE"]
    DB[("PostgreSQL")]
    Storage[("Artifact storage<br/>(filesystem)")]
    Temporal["Temporal"]
    CPU["cpu-worker<br/>workflow, FFmpeg, artifacts"]
    STT["stt-worker<br/>engine calls"]
    Engine["faster-whisper engine<br/>(own image, own network)"]
    Fetcher["yt-dlp fetcher<br/>(own image, fetch network)"]

    Clients -->|"/api/v1"| API
    API --> DB
    API --> Storage
    API --> Temporal
    API -.->|"health, capabilities"| Engine
    Temporal -->|"transcription-cpu"| CPU
    Temporal -->|"transcription-stt"| STT
    CPU --> DB
    CPU --> Storage
    STT --> DB
    STT --> Storage
    STT -->|"http-stt-v1"| Engine
    CPU -->|"POST /v1/fetch (URL jobs)"| Fetcher
```

| Component | Code | Does | Never does |
| --- | --- | --- | --- |
| `api` | `mx_transcription.api` | Auth, request validation, streamed uploads, engine discovery and the submission gate, job lifecycle, artifact and segment retrieval, SSE, starting and cancelling workflows | Load a model or run FFmpeg |
| `cpu-worker` | `workers.cpu_main` | Hosts `TranscriptionWorkflow`; probes, validates and normalizes media; builds the canonical transcript; renders artifacts; writes status | Call an engine or import an ML library |
| `stt-worker` | `workers.stt_main` | Sends normalized audio to the job's engine, streams engine progress to the job row, stores the engine result | Load a model, run FFmpeg or host workflows |
| Engine service | `engines/faster-whisper` | Loads one Whisper model (CPU int8 or CUDA) and serves `/health`, `/v1/capabilities`, `/v1/audio/transcriptions` | Know about Temporal, PostgreSQL, jobs, MCP or mx-knowledge |
| Fetcher service | `fetchers/yt-dlp` | Downloads one media URL for the cpu worker at `POST /v1/fetch`, guarded at connect time against private/resolved addresses, with byte and duration caps | Know about Temporal, PostgreSQL, jobs, MCP or mx-knowledge |

The three core roles share one Python package and one Dockerfile (targets `api`, `cpu-worker`, `stt-worker`). Only the `cpu-worker` image contains FFmpeg. The engine and the fetcher are separate projects, each with its own `pyproject.toml`, lock file and image. A test blocks `torch`, `whisper`, `faster_whisper`, `ctranslate2`, `numpy`, `pgvector`, `yt-dlp` and `sentence_transformers` and imports every core module to keep it that way (`tests/test_dependency_isolation.py`).

## Package layout

```text
src/mx_transcription/
  api/              routes, auth, errors, uploads, SSE, services wiring, OpenAPI export
  domain/           canonical transcript (transcript.py) and job lifecycle (jobs.py)
  formats.py        JSON, TXT, SRT and WebVTT renderers
  media/            FFprobe/FFmpeg (probe.py), upload sniffing, safe async subprocesses
  persistence/      SQLAlchemy models, sessions, repositories
  storage/          ArtifactStore protocol, filesystem store, keys, safe file writes
  transcription/    capability model and engine table, provider contract, HTTP provider
  workers/          workflow, CPU and STT activities, worker entry points, shared types
engines/faster-whisper/   independent inference service (separate project)
fetchers/yt-dlp/          independent URL fetch service (separate project)
migrations/               Alembic
deploy/                   Dockerfile, docker-compose.yml, .env.example
```

## A transcription, end to end

```mermaid
sequenceDiagram
    participant C as Client
    participant A as api
    participant T as Temporal
    participant W as cpu-worker
    participant S as stt-worker
    participant E as engine
    C->>A: POST /api/v1/transcriptions (fields, then file)
    A->>E: GET /health, /v1/capabilities (submission gate)
    A->>A: stream file to storage, hash, insert job (queued)
    A->>T: start TranscriptionWorkflow(job_id, engine, options)
    A-->>C: 202 job
    T->>W: prepare_media: ffprobe, validate, normalize to 16 kHz mono FLAC
    T->>S: transcribe_audio
    S->>E: POST /v1/audio/transcriptions (stream=true)
    E-->>S: progress events ... result
    S->>S: store engine result (reused on retry)
    T->>W: finalize_transcript: canonical JSON, TXT, SRT, VTT, segment rows
    W-->>C: (SSE) snapshot ... update ... complete
    C->>A: GET .../transcript, .../segments, .../artifacts/{fmt}
```

1. **Submit.** Form fields arrive before the file. When the file part starts, the API looks up an existing job for the request's `Idempotency-Key` (when present). For a fresh submission it resolves the engine (an omitted engine becomes the current default) and checks the request against that engine's live capabilities; a keyed replay skips the engine gate and fingerprints against the stored job's engine. Only then does it accept the file, streaming it into staging with a byte limit, a leading-byte check and a running SHA-256. The source is stored under `jobs/<id>/source/`, the job row is inserted as `queued`, and the workflow starts from the stored row. A confirmed rejection or unresolved workflow start keeps the row and files and answers 503 `workflow_unavailable` with `Location`, retryable with the same key (a rejection whose probe finds the workflow returns 202); replays never delete. `POST .../from-url` uses the same key-first replay path and gate, with a JSON body: a confirmed rejection or unresolved start keeps the row and answers 503 with `Location`, retryable with the same key (a rejection whose probe finds the workflow returns 202); only the validated URL is stored and the media itself arrives in step 1a.
1a. **Download** (`cpu-worker`, URL jobs only). `fetch_media` streams the URL through the fetcher with the upload byte cap and the same leading-byte and extension checks, writing progress in the `downloading` stage (0–0.05). The commit of the source object and the job's source fields is one uninterruptible step; a cancellation before it deletes the partial staging file.
2. **Prepare** (`cpu-worker`). FFprobe must find an allowed container and an audio stream, and the duration must be within `MAX_MEDIA_DURATION_SEC`. FFmpeg writes the first audio stream as 16 kHz mono 16-bit FLAC. Video tracks are dropped here.
3. **Transcribe** (`stt-worker`). The activity first looks for a stored engine result with the same fingerprint (audio SHA-256, engine, language, options). If there is none, it calls the job's engine. Progress events become `progress`/`progress_detail` on the job row, written at most every 2 s. The result is stored as `jobs/<id>/work/engine-result.json` as soon as it arrives.
4. **Finalize** (`cpu-worker`). The engine result becomes the canonical transcript, which is validated and then rendered into each requested format. Segments are written to `transcript_segments` for paging, and a result summary goes on the job.
5. **Complete.** The final status write runs even if a cancellation arrives during it.

## Durable execution

`TranscriptionWorkflow` runs on the `transcription-cpu` queue and passes only ids, storage keys and small metadata between activities, never audio or transcript text. A test checks the transcript text never appears in workflow history.

| Activity | Queue | Timeouts | Retries |
| --- | --- | --- | --- |
| `mark_job` | cpu | 30 s | 5 attempts |
| `fetch_media` | cpu | `FETCH_TIMEOUT_SEC` + 120 s start-to-close, 60 s heartbeat | 3 attempts, 2 s initial; only connection-level failures retry, typed `media_unavailable`/`media_too_large` do not |
| `prepare_media` | cpu | 1 h start-to-close, 60 s heartbeat | 3 attempts; `media_invalid` and `media_too_long` are not retried |
| `transcribe_audio` | stt | 5 h start-to-close, 12 h schedule-to-close, 60 s heartbeat | 6 attempts, 10 s initial backoff ×2, capped at 2 min. Outages (connection refused, 5xx) retry; a timeout retries once; `engine_rejected` (4xx) and `engine_invalid_response` do not retry |
| `finalize_transcript` | cpu | 15 min, 60 s heartbeat | 3 attempts; `transcript_invalid` is not retried |

- **Heartbeats.** Long activities heartbeat every 10 s, so a dead worker's attempt fails within about a minute and is retried on another worker. The workers cap the SDK's heartbeat throttle at 5 s, because cancellation reaches an activity only through a heartbeat reply.
- **Idempotency.** Status writes from workers apply only to active jobs, so a terminal status is final. Segment and artifact writes replace earlier rows, and storage writes are atomic replaces. A retried attempt therefore converges on the same state instead of duplicating it.
- **No repeated inference.** The engine result is stored before the activity returns. A retry after a crash, or after a database error that follows the engine call, reuses it.
- **Cancellation.** `POST .../cancel` sets `cancel_requested` and cancels the workflow. The running activity notices on its next heartbeat. FFmpeg's process group is killed, the engine request is abandoned, a streaming engine stops decoding at the next segment, and a URL download in progress discards its partial staging file. The job becomes `cancelled`. Cancellation is best effort: a step that finishes before the request reaches it keeps its result, and a short job may complete anyway.
- **Late or stale workflow starts.** The worker refuses the initial running-state write for a terminal, deleted or cancellation-requested queued job, refuses any running-state write for a terminal or deleted job, and stops the workflow before the next activity, so a workflow started after cancellation or deletion performs no media work or artifact writes.
- **Recovery.** A job whose workflow is gone (terminated, timed out, or never started past a 60 s grace period) is marked `failed` with `workflow_lost` when it is next read or streamed.
- **Accepted work never switches engines.** The engine is chosen at submission and stored on the job and the workflow input. Workers do not re-check engine state, so accepted work finishes even if its engine is disabled later.

## Engines and the provider abstraction

`transcription/capabilities.py` lists installed engines. Each row gives the engine's name, the provider contract it speaks (`http-stt-v1`), its default URL, and the most its provider can do (`declared`). A running engine reports what its actual model can do at `GET /v1/capabilities`; an English-only model, for example, lists only `en`. The API validates submissions against that live answer, cached for 30 s, and falls back to `declared` only to describe an engine it cannot reach.

`TranscriptionProvider` (`transcription/providers/base.py`) has three methods: `health`, `describe` and `transcribe`. `HttpTranscriptionProvider` implements it for the `http-stt-v1` contract ([engine-contract.md](engine-contract.md)), whose request fields follow OpenAI's transcription API. Adding an engine that speaks the same contract takes only a row in the table and its URL setting. A different wire protocol needs a new provider class, and the public API and canonical transcript do not change.

`engine_config` (one row) holds the enabled engines and the default. The API seeds it from `STT_ENABLED_ENGINES` and `STT_DEFAULT_ENGINE` at startup whenever those values change, and `PATCH /api/v1/engines` (admin key) edits it live with a compare-and-set. Engine URLs and engine keys come only from the environment.

The initial engine is faster-whisper; [decision-log.md](decision-log.md) records why.

## Canonical transcript

`domain/transcript.py` defines schema `1.0`:

```json
{
  "schema_version": "1.0",
  "transcription_id": "3bcd12b15e7c470593a327502fcd7eee",
  "source": {"filename": "lecture.mp4", "content_type": "video/mp4", "size_bytes": 219566,
             "sha256": "...", "duration_seconds": 18.07, "format_name": "mov,mp4,m4a,3gp,3g2,mj2",
             "has_video": true, "audio_codec": "aac"},
  "audio": {"format": "flac", "sample_rate": 16000, "channels": 1, "sha256": "...", "duration_seconds": 18.07},
  "engine": {"name": "faster-whisper", "provider": "http-stt-v1", "model": "base",
             "model_version": "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66"},
  "request": {"language": null, "word_timestamps": true, "options": {}},
  "language": "es",
  "language_detection": {"source": "detected", "probability": 0.975},
  "text": "Hoy vamos a hablar de ...",
  "segments": [
    {"id": "seg-000001", "index": 0, "start_seconds": 0.0, "end_seconds": 3.52,
     "text": "Hoy vamos a hablar de ...", "char_start": 0, "char_end": 61, "speaker": null,
     "words": [{"text": "Hoy", "start_seconds": 0.0, "end_seconds": 0.4, "probability": 0.91}],
     "engine_metadata": {"avg_logprob": -0.21, "no_speech_prob": 0.01}}
  ],
  "features": {"segment_timestamps": "present", "word_timestamps": "present", "speaker_labels": "unsupported"},
  "processing": {"pipeline_version": "mx-transcription/0.1", "started_at": "...", "completed_at": "...",
                 "inference_seconds": 1.9, "warnings": []},
  "stats": {"segment_count": 3, "word_count": 43, "character_count": 213}
}
```

- **Nothing is invented.** Timestamps, words, probabilities, language and speakers come only from the engine. A value it did not produce is `null`, and `features` says why: `not_requested`, `unsupported` or `not_produced`. No confidence score is computed. MxWhisper stored an average of a key Whisper never returns, which was always `0.0`.
- **Text is preserved.** `text` joins the engine's segment texts using the engine's own spacing (no spaces are added for Chinese or Japanese). `char_start`/`char_end` locate each segment in `text`, so a consumer can map a span of text to a time range.
- **Validation.** A negative or non-finite time, an end before its start, or a segment that starts after the audio ends fails the job (`transcript_invalid`). Whisper can end its last segment several seconds past the audio (its final window is padded). That end is kept as reported and noted in `processing.warnings`, as are words slightly outside their segment, out-of-order segments (which are sorted by start time) and a language mismatch.
- **Speakers** are diarization labels, never identities. Diarization says that two turns share a voice, not whose voice it is. No engine produces them yet.
- **Evolution.** Minor versions add fields; major versions change existing ones. Readers ignore unknown fields.

Artifacts (`formats.py`) are all rendered from this model. TXT is `text`. SRT and WebVTT have one cue per non-empty segment, with times rounded to whole milliseconds. WebVTT escapes `&`, `<` and `>`, and its cue ids are the segment ids.

## Persistence and storage

PostgreSQL holds application state (`persistence/models.py`, migrations `0001`–`0002`):

| Table | Holds |
| --- | --- |
| `transcription_jobs` | Status, stage, progress, `revision`, engine and options, `source_url` (URL jobs) and source metadata (name, type, size, SHA-256, key — nullable until a URL download lands), probe results, result summary, failure code and message, `idempotency_key` (unique), `request_fingerprint`, `submitted_by` (a short key hash) and timestamps |
| `transcript_segments` | One row per segment, indexed by `(job_id, start_seconds)` for paging and time ranges |
| `artifacts` | Kind (`source`, `audio`, `engine_result`, `transcript`), format, storage key, content type, size and SHA-256 |
| `engine_config` | Enabled engines and the default |

pgvector is not required or installed. A test checks that the migrated schema has no `vector` extension.

Objects live behind the `ArtifactStore` protocol (`storage/base.py`), addressed by keys, never paths:

```text
jobs/<job_id>/source/<sanitized original name>
jobs/<job_id>/work/audio.flac
jobs/<job_id>/work/engine-result.json
jobs/<job_id>/artifacts/transcript.{json,txt,srt,vtt}
.staging/                                 uploads and atomic writes in progress
```

The filesystem store resolves every key under `STORAGE_ROOT` and refuses `..`, absolute paths and symlinks that escape it. It writes through a temp file and `os.replace`. Media tools and HTTP range responses need real files, so the protocol has `local_path()`, which yields a local file (a temporary download on a remote store), and `local_file()`, which returns the object's own path or `None`. An S3-compatible store (SeaweedFS is the preferred self-hosted option) can implement the same protocol without changing callers. The API, `cpu-worker` and `stt-worker` mount the same root.

**Retention and cleanup.** Nothing expires automatically. A job and all its objects stay until `DELETE /api/v1/transcriptions/{id}`, which is allowed once the job is terminal and removes the rows and the `jobs/<id>/` prefix. The normalized audio and engine result are kept, so a transcript can be rebuilt without repeating normalization or inference. Integrity: every artifact row records size and SHA-256; downloads carry the SHA-256 as their `ETag`.

## Security model

| Concern | Control |
| --- | --- |
| API authentication | Service API keys (`API_KEY`, comma-separated for rotation), compared in constant time; Bearer or `X-API-Key`. The API refuses to start without a key unless `ALLOW_UNAUTHENTICATED=true` |
| Administrative operations | `PATCH /api/v1/engines` needs a key from `ADMIN_API_KEY`; with none configured it is refused |
| Resource isolation | **None.** Every holder of a service key can list, read, cancel and delete every job. `submitted_by` records a 12-character hash of the submitting key for auditing only. Suitable for a trusted deployment; per-user isolation is future work |
| Upload limits | Byte limit enforced while streaming (`MAX_UPLOAD_BYTES`, default 2 GiB) and on `Content-Length`; duration limit after probing (`MAX_MEDIA_DURATION_SEC`, default 6 h) |
| Media validation | Extension allowlist and leading-byte check in the API; FFprobe container allowlist (no HLS, concat or other formats that open further inputs) and an audio-stream requirement in the worker |
| Path traversal | Client filenames are rejected if they contain separators or `..`, and are stored only in sanitized form inside a per-job key; every key is confined to the storage root; job ids must be 32 hex characters |
| Subprocesses | FFmpeg/FFprobe run with argument lists (no shell), `-protocol_whitelist file`, timeouts, capped output, and their own process group, killed on timeout or cancellation |
| Secrets | From the environment only; never logged; `repr` of settings hides them. Compose refuses to start without `API_KEY`, `ENGINE_API_KEY` and `POSTGRES_PASSWORD` |
| Log sanitization | Logs carry ids, statuses, sizes and durations; never keys, file contents or transcript text. Tool error messages shown to clients have storage paths replaced by file names; engine URLs never appear in API responses |
| Artifact access | Every download goes through an authenticated route; SSE accepts a 60-second token scoped to one job for browsers |
| Inference isolation | The engine requires `ENGINE_API_KEY`, publishes no host port, and sits on an internal Compose network with no route out; it loads its model offline from a volume filled by the one-shot `engine-fetch` service |
| URL ingestion | `POST .../from-url` is refused at submission for non-http(s) schemes, credentials, length over 2048, or literal private/reserved hosts (no job created). The fetcher service re-checks every socket its Python process opens at connect time against the address actually dialed — covering DNS re-resolution and mid-download redirects — and holds only `FETCH_API_KEY`, publishes no port, and sits on an internal `fetch` network with the cpu worker as its only peer; a yt-dlp JS-execution subprocess is outside that in-process guard, but the egress-only network means no path reaches a postgres, Temporal, API, or engine. Residual risks: the fetcher's own redirects legitimately egress on the egress network (firewall private ranges there if you want belt and braces), and a transient site failure that yt-dlp phrases as "unavailable" surfaces as permanent `media_unavailable` (not retried) |

## Testing without a GPU

The default suite (`uv run pytest`) runs on CPU only and downloads no model. It uses an in-memory engine that speaks the `http-stt-v1` contract (`tests/fakes/engine.py`), a fake fetcher speaking the fetcher contract (`tests/fakes/fetcher.py`) so URL tests open no sockets, SQLite for repositories and API tests, real FFmpeg for media tests, and a local Temporal dev server for the workflow tests. That server's CLI is downloaded once on first use. `-m postgres` runs the migration and repository suite against a real PostgreSQL. The engine project has its own tests with a stub model and an opt-in real-model test, as does the fetcher project. Results of each run are recorded in [baseline-status.md](baseline-status.md).
