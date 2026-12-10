# Integration requirements for mx-knowledge

mx-knowledge will use mx-transcription instead of MxWhisper as its transcription provider. This page is for the developers of that integration. It records what mx-knowledge expects today (inspected at commit `8acf2d5`), what mx-transcription offers, and what mx-knowledge will need to change. Nothing in mx-knowledge was modified.

Dependency direction: **mx-knowledge → mx-transcription REST API**. mx-transcription never calls mx-knowledge.

## What mx-knowledge expects today

- `src/mx_knowledge/ingestion/contract.py` routes `audio/wav`, `audio/mpeg` and `audio/mp4` to a reserved `TRANSCRIPTION` provider, which is not implemented yet. Video types are not routed.
- `docs/reference-research.md` describes the MxWhisper flow it planned to use: `POST /audio/upload` → `POST /transcriptions/{id}/transcribe` → poll `GET /job/{id}` → `GET /transcriptions/{id}?include_chunks=`, reading chunks with `start_time`/`end_time` and `start_char_pos`/`end_char_pos`. It notes that MxWhisper has no cancel endpoint and that its chunks carry LLM topic summaries and keywords.
- Its data model anchors each chunk to a character offset and a native unit (a timestamp for audio). It wants effectively-once submission, prompt retrieval of results into its own storage, and reprocessing without repeating transcription.

## What mx-transcription offers

| Need | mx-transcription |
| --- | --- |
| Submit media | One call: `POST /api/v1/transcriptions` (multipart, fields before the file). Audio and video |
| Effectively-once submission | `Idempotency-Key` header; a replay returns the original job (200) |
| Progress and completion | `GET /api/v1/transcriptions/{id}` or SSE `/events`; stable failure codes |
| Cancel | `POST /api/v1/transcriptions/{id}/cancel` |
| Text with timestamps | Canonical transcript: segments with `start_seconds`/`end_seconds` and `char_start`/`char_end` into `text`; optional word timestamps |
| Provenance | Source SHA-256, normalized audio SHA-256, engine, model and model revision, language and how it was determined, processing warnings |
| Large transcripts | Paged and time-ranged `/segments`; range-capable artifact downloads with SHA-256 |
| Retention | Results stay until deleted, so a later fetch or re-fetch works |

## Required changes in mx-knowledge (future work)

1. **New adapter.** Implement the `TRANSCRIPTION` provider against mx-transcription's REST API instead of MxWhisper's. It should:
   - Send `POST /api/v1/transcriptions` with `Idempotency-Key` set to a stable id of the ingestion attempt (for example the ingestion job id), so retries never create a second job.
   - Wait with SSE `/events` and fall back to polling, within its own deadline. Treat `failed` with `media_invalid` or `media_too_long` as permanent, and `engine_unavailable` or `workflow_lost` as retryable by resubmitting with a new key.
   - Fetch `GET .../transcript` once complete and store it in mx-knowledge's own storage. Optionally delete the job afterwards to reclaim space.
2. **Map segments to chunks, not chunks to segments.** mx-transcription returns no semantic chunks, topics or keywords; those are mx-knowledge's job. Build chunks from segments: `char_start`/`char_end` give the character anchor and `start_seconds`/`end_seconds` the native-unit span. Keep `transcript.text` as the content version.
3. **Record provenance.** Keep `engine.name`, `engine.model`, `engine.model_version`, `source.sha256`, `schema_version` and `processing.pipeline_version` with the content version. Reprocessing can then reuse the stored transcript; it never needs to transcribe again unless the audio or the requested engine changes.
4. **Media types.** Extend routing to the formats mx-transcription accepts, notably video (`video/mp4`, `video/webm`, `video/quicktime`) and `audio/ogg`, `audio/flac`, `audio/webm`. mx-transcription validates by content, so the adapter can pass the original file name and bytes.
5. **Configuration.** Base URL and API key from the environment (never in requests to other services). The key is a service key; mx-transcription has no per-user isolation, so mx-knowledge must enforce its own tenancy.
6. **Contract pinning.** Pin a copy of `docs/openapi.json` at a known mx-transcription commit and validate the adapter's requests and a fake server's replies against it, as mx-tts-mcp does for mx-tts-engine.
7. **Language.** Pass `language` when the source language is known; otherwise read `language` and `language_detection` from the transcript. A detected language comes with the engine's probability.
