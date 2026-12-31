# API guide

This guide is for developers of clients of mx-transcription: applications, automation, mx-knowledge and the future mx-transcription-mcp. The exact contract is [openapi.json](openapi.json), generated from the code; a test fails if it drifts. A running API also serves it at `/openapi.json` with interactive docs at `/docs`.

## Conventions

- **Base path.** Every application route is under `/api/v1/`. `GET /healthz` (liveness) and `GET /readyz` (readiness: database, storage, Temporal) are unversioned and unauthenticated.
- **Auth.** Send `Authorization: Bearer <key>` or `X-API-Key: <key>`. Keys are never accepted in a query string. `PATCH /api/v1/engines` needs an admin key.
- **Ids.** Jobs have 32-character hex ids. Workflow ids are internal; do not parse them.
- **Errors.** Intentional errors return `{"detail": "...", "code": "..."}`. Branch on `code`, never on `detail`. Request-schema 422s keep FastAPI's body (`detail` is a list, no `code`).

| Status | `code` | Meaning | What to do |
| --- | --- | --- | --- |
| 401 | `unauthorized` | Missing or wrong key | Fix the key |
| 403 | `forbidden` | Admin operation with a service key | Use the admin key |
| 404 | `not_found` | Unknown job, engine or artifact | Check the id |
| 409 | `engine_disabled` | The requested engine is not enabled | Pick an enabled engine |
| 409 | `not_complete` | Results requested before completion | Wait for `complete` |
| 409 | `job_terminal` | Cancel of a finished job | Nothing to do |
| 409 | `job_active` | Delete of a running job | Cancel first |
| 409 | `idempotency_conflict` | `Idempotency-Key` reused for a different request | Use a new key |
| 409 | `config_conflict` | Concurrent engine configuration edits | Retry |
| 409 | `ingestion_disabled` | `POST /from-url` on a deployment without a fetcher | Upload the file instead |
| 413 | `payload_too_large` | Upload over the limit | Use a smaller file |
| 422 | `validation_error` | Bad field, unknown engine, malformed body | Fix the request |
| 422 | `unsupported_media` | Wrong extension, leading bytes or file name | Send a supported audio or video file |
| 422 | `unsupported_capability` | Language, option or feature the engine cannot do | Check `GET /api/v1/engines/{name}` |
| 503 | `engine_unavailable` | The engine is not answering its health check | Retry later; nothing was stored |
| 503 | `workflow_unavailable` | Temporal unreachable, or workflow start confirmed rejected or unresolved | Retry later; a submission 503 carries `Location` and keeps the job — retry with the same key, or poll `Location` if no key was sent. `POST .../cancel` can also answer 503 without `Location`; `cancel_requested` may already be set, so the job is not unchanged |

## Submitting media

`POST /api/v1/transcriptions` takes `multipart/form-data`. **Send form fields before the file part**: the API validates them against the engine before reading the media, so a bad request fails fast. A field after the file is a 422.

| Field | Default | Meaning |
| --- | --- | --- |
| `file` | required | The audio or video file. Extensions: wav, mp3, flac, ogg, oga, opus, m4a, aac, mp4, m4v, mov, webm, mkv, avi, wma, wmv, aiff, aif |
| `engine` | current default | Engine name; stored on the job and never changed |
| `language` | detect | ISO 639-1 code (`es`), or omit / `auto` to detect |
| `word_timestamps` | `false` | Word-level timestamps; 422 if the engine cannot |
| `formats` | all | Comma-separated subset of `json,txt,srt,vtt`; JSON is always produced |
| `options` | `{}` | JSON object of engine options listed in the engine's capabilities, e.g. `{"beam_size": 5, "vad_filter": true}` |

```bash
curl -s -H "Authorization: Bearer $API_KEY" \
  -H "Idempotency-Key: lecture-42" \
  -F language=es -F word_timestamps=true -F formats=srt,vtt \
  -F file=@lecture.mp4 \
  http://127.0.0.1:8020/api/v1/transcriptions
```

The reply is `202` with the job and a `Location` header. With an `Idempotency-Key`, sending the same request again (same file, same fields) returns the original job with `200` and `Idempotent-Replayed: true`. This makes a submission safe to retry after a lost reply or a timeout. The replay is decided before the engine gate, using the stored job's engine, so it still returns the original job while the engine is unavailable or the default engine has changed. The same key with a different request is `409 idempotency_conflict`. Keys are kept for the life of the job.

If workflow startup is confirmed rejected (a definitive rejection plus a probe confirming no workflow) or cannot be confirmed, the response is `503 workflow_unavailable` with a `Location` header; the job row and source file are kept. A definitive rejection whose probe finds the workflow returns 202 with the job kept. Retry with the same key to confirm or resume starting that job. If that kept job is later marked `failed` with `error.code = "workflow_lost"` because its workflow never started, the key stays pinned to the failed job; submit again with a new key.

### Submitting a URL

`POST /api/v1/transcriptions/from-url` takes a JSON body — the same fields as the upload form with `url` in place of `file` — and downloads the media itself before preparing. It is served only when the deployment has a fetcher configured (`GET /api/v1/capabilities` → `url_ingestion.enabled`); otherwise it answers `409 ingestion_disabled`.

```bash
curl -s -H "Authorization: Bearer $API_KEY" \
  -H "Idempotency-Key: talk-42" \
  -H "Content-Type: application/json" \
  -d '{"url": "https://example.org/talk.mp3", "language": "es"}' \
  http://127.0.0.1:8020/api/v1/transcriptions/from-url
```

The URL must be http(s), at most 2048 characters, carry no credentials, and not name a literal private or reserved address; anything else is `422 validation_error` and creates no job. Where the link resolves is checked again at download time by the fetcher, so a URL that passes here can still fail later with `error.code = "media_unavailable"`. The new job reports `stage: "downloading"` (progress 0–0.05) before `preparing`; `source.url` echoes the submitted link, and `source.filename/sha256/size_bytes/content_type` stay `null` until the download lands. Byte and duration limits are the same as for uploads (`url_ingestion` in `/api/v1/capabilities`); over them the job fails with `media_too_large` or `media_too_long`.

The fetcher selects a direct HTTP(S) media representation. Playlists, live streams, and sources available only as segmented streams fail with `media_unavailable`. The worker retries temporary origin failures within its three-attempt limit.

The same idempotency key, normalized URL, and options replay the original job. Normalization lowercases the scheme and host, keeps the query, and drops the fragment. Reusing the key for a different request returns `409 idempotency_conflict`. A confirmed rejection or unresolved workflow start keeps the job and answers `503 workflow_unavailable` with a `Location` header; retry with the same key. A definitive rejection whose probe finds the workflow returns 202. If the job is later marked `failed` with `error.code = "workflow_lost"` because its workflow never started, that key stays pinned to the failed job; submit again with a new key.

## Following a job

A job moves `queued` → `running` → `complete` | `failed` | `cancelled`. While running, `stage` is `downloading` (URL submissions only, 0–0.05 of `progress`), `preparing`, `transcribing` or `finalizing`. `progress` runs from 0 to 1, and in the transcribing stage `progress_detail` has `processed_seconds` and `total_seconds` from the engine.

**Polling.** `GET /api/v1/transcriptions/{id}` returns the current job. A job whose workflow has died is reported `failed` with `error.code = "workflow_lost"` instead of staying `running` forever.

**SSE.** `GET /api/v1/transcriptions/{id}/events` streams:

```text
retry: 3000

id: 0
event: snapshot
data: {"id": "...", "status": "queued", "stage": "queued", "progress": 0.0, ...}

id: 3
event: update
data: {"id": "...", "status": "running", "stage": "transcribing", "progress": 0.457,
       "progress_detail": {"processed_seconds": 225.02, "total_seconds": 503.96}, ...}

: keepalive

id: 9
event: update
data: {"id": "...", "status": "complete", ...}
```

`snapshot` comes first and `update` follows each change; `deleted` is sent if the job is removed. The stream closes after a terminal status. Each event's data is the same object `GET` returns, and `id` is the job's `revision`. **Reconnecting** (browsers do it automatically after `retry`) yields a fresh `snapshot` of the current state, so missed intermediate updates never leave a client out of date. Browsers, which cannot send headers on `EventSource`, first call `POST /api/v1/auth/sse-token` with `{"resource_id": "<job id>"}` and append `?sse_token=<token>`. The token is valid for 60 s and one job, so request a fresh one on every reconnect.

A bounded wait, the pattern mx-tts-mcp uses, is: read the job, follow `/events` until a terminal status or your deadline, and fall back to polling `GET` if the stream fails.

**Failure codes** in `error.code`: `media_invalid`, `media_too_long`, `media_unavailable` (URL fetch refused or gone), `media_too_large`, `engine_unavailable` (after retries), `engine_rejected`, `engine_timeout`, `engine_invalid_response`, `transcript_invalid`, `workflow_lost`, `internal_error`.

**Cancel and delete.** `POST .../cancel` returns 202 with `cancel_requested: true`; the job becomes `cancelled` once its running step stops. Cancellation is best effort: a job whose last step is already finishing may still complete. `DELETE /api/v1/transcriptions/{id}` removes a finished job and all of its files (204), and is 409 `job_active` while the job runs.

## Results

Once `status` is `complete`, `links` lists the result URLs:

| Route | Returns |
| --- | --- |
| `GET .../transcript` | The canonical transcript (schema 1.0), streamed from storage. See [architecture.md](architecture.md#canonical-transcript) |
| `GET .../segments?offset=&limit=&start_seconds=&end_seconds=&include_words=` | A page of segments `{total, offset, limit, next_offset, items}`. A time range keeps segments that overlap it; `limit` is at most 1000 |
| `GET .../artifacts` | `[{format, content_type, size_bytes, sha256, url, created_at}]` |
| `GET .../artifacts/{json\|txt\|srt\|vtt}` | The file, with `ETag` = SHA-256, `Content-Disposition` and HTTP range support |

Large transcripts never need to be loaded whole: page through `segments`, ask for a time range, or download an artifact with `Range` requests. Verify a download against `sha256` from the listing.

Results stay available until the job is deleted; nothing expires on its own.

## Discovery

| Route | Returns |
| --- | --- |
| `GET /api/v1/capabilities` | API and schema versions, installed/enabled/default engines, artifact formats, upload limits and extensions, and the `url_ingestion` block (`enabled`, byte and duration limits) |
| `GET /api/v1/engines` | Each installed engine: `state` (`running`, `unavailable`, `disabled`), served `model` and `model_version`, and `capabilities` with `capabilities_source` (`engine` when reported live by the running model, `declared` while unreachable) |
| `GET /api/v1/engines/{name}` | One engine |
| `PATCH /api/v1/engines` | Admin key: `{"enabled_engines": [...], "default_engine": "..."}`, applied atomically |
| `GET /api/v1/version` | Application, API and transcript schema versions |

Capabilities list `languages`, `language_detection`, `segment_timestamps`, `word_timestamps`, `speaker_diarization`, `translation`, `tasks`, `options` (each with type and bounds) and `progress_events`. Check them before submitting to avoid a 422.
