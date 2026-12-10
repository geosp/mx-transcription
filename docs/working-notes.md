# Working notes

Checklist kept while establishing the baseline (brief §17). Not a substitute for the formal implementation plans that will follow.

## Steps

- [x] 1. Inspected the four reference repositories read-only from fresh clones; recorded commits ([source-extraction.md](source-extraction.md)).
- [x] 1. Classified MxWhisper components (REUSE/ADAPT/REPLACE/REMOVE/DEFER) and recorded its defects.
- [x] 2. Project foundation: uv, Python 3.12, `src/` layout, pytest, Ruff, mypy strict, Pydantic Settings.
- [x] 3. Extracted transcription models, ffprobe metadata, filename sanitizing, checksums, SRT generation, heartbeat pacemaker, workflow shape; dropped chunking, embeddings, topics, collections, pgvector, Ollama, Authentik.
- [x] 4. Provider abstraction, `http-stt-v1` contract, faster-whisper engine service, live capability discovery, health checks, dependency-isolation tests.
- [x] 5. PostgreSQL models and Alembic migration, filesystem artifact store, Temporal workflow and activities, CPU and STT workers, job lifecycle.
- [x] 6. Versioned REST API, API keys and admin key, streamed uploads, submission gate, idempotency, transcript/segments/artifacts, engine routes, SSE, committed OpenAPI.
- [x] 7. Docker Compose: core images per role, engine image, internal inference network, offline model loading, migrations service.
- [x] 8. Automated tests, PostgreSQL suite, real-model engine test, Compose stack with real inference, independent HTTP client, failure handling; reference repositories verified unchanged.

## Things learned along the way

- faster-whisper 1.2.1 breaks with PyAV 19 (`metadata_errors`); pinned `av<19` (decision D12). Only a real-model run showed it.
- Temporal's Python SDK throttles heartbeats to 0.8 × `heartbeat_timeout`; cancellation waited ~48 s until the throttle was capped at 5 s (D13).
- `"..mp3"` sanitizes to `mp3`: `os.path.splitext` treats a leading dot as part of the name. Harmless, but surprising.
- FFprobe error text includes the input path; it is now scrubbed before reaching clients.

## Open questions for the owner

- Per-user isolation: is the trusted service-key model enough for the first consumers (mx-knowledge, MCP), or should job ownership be enforced per key?
- Retention: should finished jobs expire automatically (and after how long), or stay until clients delete them?
- GPU: which host and CUDA version should the engine image target?
