# mx-transcription core images, one target per role:
#
#   api         FastAPI + PostgreSQL + Temporal client. No FFmpeg, no model libraries.
#   cpu-worker  The workflow and media activities. Adds FFmpeg/FFprobe.
#   stt-worker  Calls engine services over HTTP. No FFmpeg, no model libraries.
#
# None of them loads a model: inference runs in engines/faster-whisper.
FROM python:3.12-slim AS base

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    STORAGE_ROOT=/data/storage \
    HOME=/tmp

WORKDIR /app
# Dependencies first so code edits do not reinstall them; --locked fails on a stale lock.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project --no-cache
COPY src ./src
COPY alembic.ini ./
COPY migrations ./migrations
RUN uv sync --locked --no-dev --no-cache

# The storage mountpoint belongs to the runtime user, so a fresh named volume is writable.
RUN mkdir -p /data/storage && chown 1000:1000 /data/storage

FROM base AS api
USER 1000:1000
EXPOSE 8000
CMD ["uvicorn", "mx_transcription.api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]

FROM base AS stt-worker
USER 1000:1000
CMD ["python", "-m", "mx_transcription.workers.stt_main"]

FROM base AS cpu-worker
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*
USER 1000:1000
CMD ["python", "-m", "mx_transcription.workers.cpu_main"]
