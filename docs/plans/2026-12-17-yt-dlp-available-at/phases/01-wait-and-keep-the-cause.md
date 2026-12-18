---
phase: 1
title: Wait for availability and keep the cause
status: done
branch: fix/7-available-at
base: f189bae342867bcbd4f1c4e0f8376e6d9af5ed23
delivers: [R1, R2, R3, R4, R5, R6, R7, R8]
design_review: { status: passed, rounds: 2, last: 2026-12-17 }
impl_review: { status: passed, rounds: 1, last: 2026-12-17 }
approved: 2026-12-17
---

# Phase 01 · Wait for availability and keep the cause

## Goal

YouTube links fetch again. A fetch that fails before streaming shows its cause in the fetcher log
and the job error message, a guard refusal fails as `refused_address`, and no refused address
leaves the fetcher.

## Tasks

Commit `270a8a4` already covers part of 1.1, 2.1, 2.3, 2.4, 2.6 and 2.7, and nothing of 1.2,
2.2 or 2.5; tick each only after its Verify passes on this branch.

### 1. Wait for availability

- [x] 1.1 In `YtDlpBackend.open`, sleep until `available_at` + 1 s before the first media request, comparing that sum with now; fail as `timeout` with the wait in the detail when it would pass the deadline; log the wait (R1, R2, D1, D2). Verify: `fetchers/yt-dlp/tests/test_backend.py` fake-clock cases for 4.5 s ahead, 0.5 s past, 2 s past, missing, and past the deadline; the ahead and deadline cases fail with the wait removed.
- [x] 1.2 In the fetch subprocess (`process._run`), send the `mx_fetcher_yt_dlp` logger, at `LOG_LEVEL` (default INFO), to stderr, leaving other loggers alone (D1). Verify: a test runs the subprocess's logging setup in a child process, emits an INFO record from `mx_fetcher_yt_dlp.backend` and a DEBUG record from `urllib3` with `LOG_LEVEL=DEBUG`, and finds only the first on stderr and nothing on stdout.

### 2. Keep the cause

- [x] 2.1 `_classify` gives HTTP errors the detail `HTTP <status> from <host>`, taking the host from the response or from the request URL `_request` passes (R3, D3). Verify: backend tests for a 403 from the media host and a 429.
- [x] 2.2 `_classify` walks `NoSupportingHandlers.unexpected_errors` and returns `refused_address` with the guard's text; `open` classifies yt-dlp request errors as well as `DownloadError` (R8, D6). Verify: with the guard installed in-process and refusing only a second loopback address, restoring both `connect` and `connect_ex` afterwards (`tests/test_guard.py` restores only `connect`), a local page redirecting there and a format on that address both fail `refused_address`; both fail differently without the change.
- [x] 2.3 The subprocess sends `detail` with `code`, and the parent rebuilds `FetchError` with it (R4, R7). Verify: a subprocess test against a local origin answering 403 gets `detail: "HTTP 403 from 127.0.0.1"`.
- [x] 2.4 The server's `_error` logs every failure at WARNING with code and full detail (R4, D4). Verify: the 2.3 test asserts the log line via `caplog`.
- [x] 2.5 `_error` returns R5's fixed text for `refused_address` (R5, D4). Verify: a server test whose backend fails `refused_address` with an address in the detail gets the fixed text, and the log line names the address.
- [x] 2.6 `FetchClient._failure` adds the fetcher's detail to the message, capped at 300 characters (R6, R7, D5). Verify: `tests/test_fetch_media.py` cases for a 403 detail, a 1,000-character detail, the activity's error message, and `refused_address` failing without a retry.
- [x] 2.7 Document `detail` in the failure section of `fetchers/yt-dlp/README.md`, and make the `refused_address` row match R5's text (R4, R5). Verify: the README gives the JSON shape, R5's fixed text, and says refused addresses are never named.

### 3. Verify and deliver

- [x] 3.1 Run lint, types and tests in both projects (R1–R8). Verify: `uv run ruff check`, `uv run mypy src` and `uv run pytest` pass in the repo root and in `fetchers/yt-dlp/`; in `fetchers/yt-dlp/`, `uv run mypy src tests` reports no more errors than on `main` (13).
- [x] 3.2 Rebuild the fetcher container and transcribe the link from issue #7 through `POST /api/v1/transcriptions/from-url` (R1). Verify: the job completes, and the fetcher log shows the wait.
- [x] 3.3 Commit the phase on its branch without a `Co-Authored-By` trailer. Verify: `git log --format=%B <base>..HEAD` has no `Co-Authored-By` line.
