# mx-transcription

Self-hosted, API-first, model-independent audio and video transcription engine.

Upload a recording through a versioned REST API. It is validated, normalized with FFmpeg and transcribed by an independent inference service, under durable Temporal workflows. The result is a structured, timestamped transcript with JSON, TXT, SRT and WebVTT artifacts. Progress streams over SSE.

**mx-transcription converts speech into structured information.** Knowledge processing (chunking, embeddings, search) belongs to [mx-knowledge](https://github.com/geosp/mx-knowledge), which consumes this API. A future mx-transcription-mcp will expose it to agents.

## At a glance

- `POST /api/v1/transcriptions` with an audio or video file returns 202 and a job; `Idempotency-Key` makes retries safe.
- `GET .../events` streams progress (SSE); `GET .../{id}` polls it.
- `GET .../transcript` returns the canonical transcript (schema 1.0): segments with timestamps, character offsets and optional word timestamps, plus provenance (source SHA-256, engine, model revision, language).
- `GET .../segments` pages through segments or filters by time range; `GET .../artifacts/{json|txt|srt|vtt}` downloads files with SHA-256 ETags and range support.
- `GET /api/v1/engines` discovers engines, their health and the live capabilities of the served model.
- The core never loads a model. The first engine, [faster-whisper](engines/faster-whisper), runs as its own service on CPU (int8) or GPU.

## Quick start

```bash
cp deploy/.env.example deploy/.env      # set API_KEY, ADMIN_API_KEY, ENGINE_API_KEY, POSTGRES_PASSWORD
docker compose -f deploy/docker-compose.yml --env-file deploy/.env up -d --build
curl -s -H "Authorization: Bearer $API_KEY" -F file=@talk.mp3 http://127.0.0.1:8020/api/v1/transcriptions
```

Development:

```bash
uv sync && uv run pytest     # CPU only, simulated inference, no model download
```

## Documentation

| Document | For |
| --- | --- |
| [docs/getting-started.md](docs/getting-started.md) | Developing, testing, deploying, configuring |
| [docs/api.md](docs/api.md) and [docs/openapi.json](docs/openapi.json) | Client developers |
| [docs/architecture.md](docs/architecture.md) | How it works: components, workflow, transcript format, storage, security |
| [docs/engine-contract.md](docs/engine-contract.md) | Adding an inference engine |
| [docs/decision-log.md](docs/decision-log.md) | Why it is built this way |
| [docs/source-extraction.md](docs/source-extraction.md) | What came from MxWhisper and mx-tts-engine |
| [docs/mx-knowledge-integration.md](docs/mx-knowledge-integration.md) | Future integration with mx-knowledge |
| [docs/baseline-status.md](docs/baseline-status.md) | What the baseline does, what was verified, known gaps |
