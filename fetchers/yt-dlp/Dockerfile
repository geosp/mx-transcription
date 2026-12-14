# mx-fetcher-yt-dlp: the only image containing yt-dlp.
# yt-dlp with default extras, FFmpeg (remuxing only; no external downloader is configured),
# and Deno as the JavaScript runtime current yt-dlp needs for YouTube extraction.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates unzip ffmpeg \
    && curl -fsSL https://github.com/denoland/deno/releases/latest/download/deno-x86_64-unknown-linux-gnu.zip \
       -o /tmp/deno.zip \
    && cd /tmp && unzip -q deno.zip -d /usr/local/bin && rm -f /tmp/deno.zip \
    && deno --version \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project --no-cache
COPY src ./src
RUN uv sync --locked --no-dev --no-cache

USER 1000:1000

EXPOSE 8192
ENTRYPOINT ["python", "-m", "mx_fetcher_yt_dlp.server", "--host", "0.0.0.0"]
CMD ["--port", "8192"]
