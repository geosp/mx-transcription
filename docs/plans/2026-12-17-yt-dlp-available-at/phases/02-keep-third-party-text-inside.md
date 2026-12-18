---
phase: 2
title: Keep third-party text inside the fetcher
status: done
branch: fix/7-available-at
base: 5e2cc8beaf609e07233799b68959ae6c2d42c21d
delivers: [R9, R10, R11]
design_review: { status: passed, rounds: 2, last: 2026-12-18 }
impl_review: { status: passed, rounds: 2, last: 2026-12-18 }
approved: 2026-12-18
---

# Phase 02 · Keep third-party text inside the fetcher

## Goal

No text from a yt-dlp exception leaves a failed fetch: responses, the fetcher's failure log and
job errors carry only details the fetcher composed, and yt-dlp's own messages reach stderr only at
`LOG_LEVEL=DEBUG`; a failure after streaming starts logs its code and detail, not a traceback. The trade-off: at INFO, a non-HTTP failure's reason is its code and exception
type only. HTTP status and host, refused-address isolation, codes, statuses, retries and the
`available_at` wait stay as phase 01 left them.

## Tasks

### 1. Regression tests first

- [x] 1.1 Add tests that fail on the phase's base (R9, R10): with real local servers, an unsupported page whose submitted URL holds a secret, and a redirect to an unsupported page whose query holds a secret the submitted URL lacks; a media request failing with a yt-dlp `RequestError` whose message holds a signed URL; through the fetch subprocess, the response detail, the server's WARNING log and the subprocess's stderr; and a later media piece redirected to another scheme with a signed URL, through the subprocess's stderr (R11). Secrets are lowercase, since the base lowercases the leaked text. Verify: each new test fails on the base commit, for the leaked secret or the traceback.

### 2. Compose details, silence yt-dlp

- [x] 2.1 `_classify`'s two `msg[:300]` fallbacks return a fixed phrase for their code plus the type name of the last yt-dlp exception the chain walk visits; the other details stay; in `YtDlpBackend.open`, `too_long` prints the parsed duration, not the site's value (R9, D7). Verify: the 1.1 detail tests pass; the HTTP status-and-host and refused-address tests pass unchanged.
- [x] 2.2 Give yt-dlp a logger that writes all its messages at DEBUG to `mx_fetcher_yt_dlp.yt_dlp` (R10, D8). Verify: the 1.1 stderr tests pass at INFO; at `LOG_LEVEL=DEBUG` yt-dlp's error reaches stderr; `DownloadError` still reaches `_classify` (codes unchanged).
- [x] 2.3 State in `fetchers/yt-dlp/README.md` that `detail` is composed by the fetcher and never carries third-party text, and that `LOG_LEVEL=DEBUG` logs yt-dlp's messages, URLs included (R9, R10). Verify: the README says both.
- [x] 2.4 In `process._run`, catch a `FetchError` from the chunk loop, log its code and detail at WARNING, and exit with status 1 (R11, D9). Verify: the 1.1 mid-stream test passes; the parent still ends the stream with its `RuntimeError`.

### 3. Verify and deliver

- [x] 3.1 Run lint, formatting, types and tests in both projects; the `available_at`, retry-mapping and refused-address tests pass unchanged (R1, R2, R5, R8, R9, R10). Verify: `uv run ruff check`, `uv run ruff format --check`, `uv run mypy src` and `uv run pytest` pass in the repo root and `fetchers/yt-dlp/`; fetcher `uv run mypy src tests` reports no more errors than on `main` (13).
- [x] 3.2 Rebuild the fetcher image, transcribe the link from issue #7 through `POST /api/v1/transcriptions/from-url`, submit an unsupported URL with a made-up token in its query, and re-run the stored-job check (R1, R9, R10). Verify: the first job completes and the fetcher log shows the wait; the second job's error and the fetcher log hold no token; no stored job error holds yt-dlp text, or any that does is cut back to its code.
- [x] 3.3 Commit on `fix/7-available-at` without a `Co-Authored-By` trailer, push, and update PR #8's description with the remediation and its verification (R9, R10). Verify: `git log --format=%B <base>..HEAD` has no `Co-Authored-By` line, and PR #8 describes phase 02.
