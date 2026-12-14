# Getting started

This page covers developing mx-transcription, running its tests, and deploying it with Docker Compose. Architecture is in [architecture.md](architecture.md); client usage in [api.md](api.md).

## Requirements

| For | Needs |
| --- | --- |
| Development and the default test suite | Python 3.12 via [uv](https://docs.astral.sh/uv/), FFmpeg/FFprobe on `PATH`. The workflow tests download the Temporal CLI dev server on first use |
| The PostgreSQL test suite | A PostgreSQL 16 you can reset |
| The Compose stack | Docker with Compose v2, about 6 GB of disk for images, more for models |
| Real inference | CPU is enough. `base` transcribes about 30× faster than real time on a recent 32-thread CPU; `small` and larger are slower but more accurate. A CUDA GPU is supported by faster-whisper, but this baseline has not been tested on one |

No GPU and no model download is needed for development or the default tests.

## Develop and test

```bash
uv sync                      # core and dev dependencies
uv run pytest                # default suite: CPU only, simulated inference
uv run ruff check . && uv run ruff format --check .
uv run mypy                  # strict
```

The default suite includes the Temporal workflow tests (`-m temporal`, run by default), which start a local dev server. Excluded by default:

```bash
# Migrations and repositories on a real PostgreSQL (the database is reset):
docker run -d --name mxt-test-pg -e POSTGRES_USER=mxt -e POSTGRES_PASSWORD=mxt-test \
  -e POSTGRES_DB=mxt_test -p 127.0.0.1:5543:5432 postgres:16
POSTGRES_TEST_URL=postgresql+asyncpg://mxt:mxt-test@127.0.0.1:5543/mxt_test uv run pytest -m postgres
```

The engine is a separate project:

```bash
cd engines/faster-whisper
uv sync
uv run pytest                                   # stub model, no download
SPEECH_SAMPLE=/path/to/speech.mp3 uv run pytest -m real_model   # downloads the tiny model (~75 MB)
```

The fetcher is one too, and its tests need no external network (they serve media from a local HTTP server):

```bash
cd fetchers/yt-dlp
uv sync
uv run pytest
```

After changing any route or model, regenerate the committed contract (a test fails otherwise):

```bash
uv run python -m mx_transcription.api.openapi
```

Schema changes need a migration:

```bash
DATABASE_URL=postgresql+asyncpg://... uv run alembic revision --autogenerate -m "describe it"
DATABASE_URL=postgresql+asyncpg://... uv run alembic upgrade head
```

## Run the stack with Docker Compose

```bash
cp deploy/.env.example deploy/.env
# Fill in API_KEY, ADMIN_API_KEY, ENGINE_API_KEY and POSTGRES_PASSWORD, for example with:
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
docker compose -f deploy/docker-compose.yml --env-file deploy/.env up -d --build
```

Compose refuses to start until the four secrets are set. On first start, `migrate` applies the database migrations and `engine-fetch` downloads `FASTER_WHISPER_MODEL` into the `engine-models` volume (once). Both then exit, and the engine loads the model offline. Check:

```bash
curl -s http://127.0.0.1:8020/healthz
curl -s http://127.0.0.1:8020/readyz
curl -s -H "Authorization: Bearer $API_KEY" http://127.0.0.1:8020/api/v1/engines
```

Transcribe a file and follow it:

```bash
JOB=$(curl -s -H "Authorization: Bearer $API_KEY" -F word_timestamps=true -F file=@talk.mp3 \
  http://127.0.0.1:8020/api/v1/transcriptions | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
curl -sN -H "Authorization: Bearer $API_KEY" http://127.0.0.1:8020/api/v1/transcriptions/$JOB/events
curl -s -H "Authorization: Bearer $API_KEY" http://127.0.0.1:8020/api/v1/transcriptions/$JOB/artifacts/srt
```

`scripts/smoke_test.py` runs a fuller check with the standard library only: submission with idempotent replay, SSE, transcript, segments, artifact integrity, and failure handling:

```bash
MXT_URL=http://127.0.0.1:8020 MXT_API_KEY=$API_KEY python3 scripts/smoke_test.py \
  talk.mp3 "lecture.mp4::language=es,formats=srt"
```

### Services, ports and networks

| Service | Image | Host port (default) | Networks |
| --- | --- | --- | --- |
| `api` | `mx-transcription/api` | `127.0.0.1:8020` | backend, inference |
| `cpu-worker` | `mx-transcription/cpu-worker` | none | backend, fetch |
| `stt-worker` | `mx-transcription/stt-worker` | none | backend, inference |
| `faster-whisper` | `mx-transcription/faster-whisper` | none | inference (internal) |
| `fetcher` | `mx-transcription/yt-dlp-fetcher` | none | egress, fetch (internal) |
| `engine-fetch` (one-shot) | same | none | egress |
| `migrate` (one-shot) | `mx-transcription/api` | none | backend |
| `postgres` | `postgres:16` | `127.0.0.1:5442` | backend |
| `temporal`, `temporal-postgres`, `temporal-ui` | Temporal 1.24.2 | `127.0.0.1:7253`, UI `127.0.0.1:8095` | backend |

The defaults avoid the ports used by mx-knowledge and mx-tts-engine. PostgreSQL, Temporal and its UI have no authentication of their own here, so they bind to loopback (`INFRA_BIND_ADDRESS`). The API also binds to loopback by default; put a TLS-terminating reverse proxy in front before setting `API_BIND_ADDRESS=0.0.0.0`.

### Configuration

Every setting is an environment variable (see `deploy/.env.example` and `src/mx_transcription/config.py`):

| Variable | Default | Meaning |
| --- | --- | --- |
| `API_KEY` | required | Service keys, comma-separated for rotation |
| `ADMIN_API_KEY` | empty | Keys for `PATCH /api/v1/engines`; empty disables it |
| `ALLOW_UNAUTHENTICATED` | `false` | Local development only |
| `DATABASE_URL` | built by Compose | `postgresql+asyncpg://...` |
| `TEMPORAL_ADDRESS`, `TEMPORAL_NAMESPACE` | `temporal:7233`, `default` | |
| `STORAGE_ROOT` | `/data/storage` | Shared by `api`, `cpu-worker`, `stt-worker` |
| `MAX_UPLOAD_BYTES` | 2 GiB | Upload limit |
| `MAX_MEDIA_DURATION_SEC` | 21600 (6 h) | Duration limit after probing |
| `STT_ENABLED_ENGINES`, `STT_DEFAULT_ENGINE` | `faster-whisper` | Seed `engine_config` when changed |
| `STT_FASTER_WHISPER_URL`, `STT_FASTER_WHISPER_API_KEY` | set by Compose | Engine address and key (environment only) |
| `STT_REQUEST_TIMEOUT_SEC` | 14400 | Bound on one engine call |
| `STT_MAX_CONCURRENT` | 2 | Concurrent engine calls per transcription worker |
| `FETCHER_URL` | empty | Fetcher address (e.g. `http://fetcher:8192`); empty means `POST /from-url` answers 409 `ingestion_disabled` |
| `FETCH_API_KEY` | empty | Bearer key shared by the CPU worker and the fetcher. The fetcher disables downloads when the key is empty. |
| `FETCH_TIMEOUT_SEC` | 1800 | Wall-time limit per fetcher request, including extraction and streaming |
| `URL_INGESTION_ENABLED` | unset | `false` disables URL ingestion even with a fetcher configured; empty follows `FETCHER_URL` |
| `CORS_ORIGINS` | empty | Browser origins; empty disables CORS |
| `LOG_LEVEL`, `LOG_FORMAT` | `INFO`, `json` in Compose | |
| `FASTER_WHISPER_MODEL` | `small` | `tiny`, `base`, `small`, `medium`, `large-v3`, `*.en`, or a Hugging Face id |
| `FASTER_WHISPER_DEVICE`, `FASTER_WHISPER_COMPUTE_TYPE` | `cpu`, `int8` | |

Changing `FASTER_WHISPER_MODEL` makes `engine-fetch` download the new model on the next `up`. Each transcript records the model and its Hugging Face revision.

### URL ingestion

`POST /api/v1/transcriptions/from-url` lets a client submit a media link instead of a file; the cpu worker downloads it through the isolated yt-dlp fetcher (details in [api.md](api.md#submitting-a-url)). The feature is off until you opt in:

1. In `deploy/.env` set `FETCHER_URL=http://fetcher:8192` and a shared `FETCH_API_KEY` (generate one as the other secrets), then `docker compose ... up -d --build`.
2. Confirm: `GET /api/v1/capabilities` reports `url_ingestion.enabled: true`, and

   ```bash
   curl -s -H "Authorization: Bearer $API_KEY" -H "Content-Type: application/json" \
     -d '{"url": "https://your.example.org/talk.mp3"}' \
     http://127.0.0.1:8020/api/v1/transcriptions/from-url
   ```

   (a real public media URL) returns 202 and the job runs `downloading` → `preparing` → … → `complete`.

The fetcher holds no secret but `FETCH_API_KEY`, and only the cpu worker can reach it. Operators can confirm the topology — from the fetcher container, no core service should be reachable:

```bash
docker exec mx-transcription-fetcher-1 python -c "
import socket
for host, port in [('postgres',5432),('temporal',7233),('api',8000),('faster-whisper',8191)]:
    try:
        socket.create_connection((host,port),timeout=2); print(host,'REACHABLE (unexpected)')
    except Exception as exc:
        print(host,'not reachable:',type(exc).__name__)"
```

For belt and braces, host firewalls can also block private ranges on the `mx-transcription_egress` network. **Rolling back** to a build without URL ingestion: drain or cancel running URL jobs first (`stage: "downloading"` in `GET /api/v1/transcriptions?status=running`), because older workers cannot run the fetch step.

### GPU (untested)

faster-whisper runs on NVIDIA GPUs through CTranslate2, which needs CUDA 12 and cuDNN 9 libraries in the engine image. The provided image installs neither, and no GPU was available while building this baseline. To try it, give the `faster-whisper` service a GPU reservation, set `FASTER_WHISPER_DEVICE=cuda` and `FASTER_WHISPER_COMPUTE_TYPE=float16`, and install the CUDA libraries, for example the `nvidia-cublas-cu12` and `nvidia-cudnn-cu12` wheels. Verify it with `scripts/smoke_test.py` before relying on it.

### Operations

- **Upgrades.** `docker compose ... up -d --build`. Migrations run before the app services start.
- **Retention.** Nothing expires on its own. Delete finished jobs with `DELETE /api/v1/transcriptions/{id}`; that removes their rows and their files. Volumes: `mx-transcription_storage-data` (media and artifacts), `mx-transcription_postgres-data`, `mx-transcription_temporal-postgres-data`, `mx-transcription_engine-models`.
- **Backups.** Back up PostgreSQL and the storage volume together; artifact rows point at storage keys.
- **Stuck jobs.** A job whose workflow died is marked `failed` (`workflow_lost`) when it is next read. The Temporal UI on port 8095 shows workflow histories.
- **Stop.** `docker compose -f deploy/docker-compose.yml --env-file deploy/.env down`; add `-v` to delete the volumes and all data.
