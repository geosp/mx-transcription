# mx-stt-faster-whisper: one Whisper model behind the http-stt-v1 contract.
# CPU by default (int8). The only image with model libraries; the mx-transcription core
# images never load a model. faster-whisper decodes audio with PyAV's bundled FFmpeg.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    HF_HOME=/data/models \
    ENGINE_MODEL_DIR=/data/models \
    HOME=/tmp

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project --no-cache
COPY src ./src
RUN uv sync --locked --no-dev --no-cache

RUN mkdir -p /data/models && chown 1000:1000 /data/models
USER 1000:1000

EXPOSE 8191
ENTRYPOINT ["python", "-m", "mx_stt_faster_whisper.server", "--host", "0.0.0.0"]
CMD ["--port", "8191"]
