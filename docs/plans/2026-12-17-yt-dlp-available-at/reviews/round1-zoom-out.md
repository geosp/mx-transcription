## Design review: docs/plans/2026-12-17-yt-dlp-available-at

The plan fixes the cause. The issue is that the fetcher requests the media before the format's `available_at`. The plan adds a wait before the first ranged request, which is what yt-dlp itself does (`yt_dlp/downloader/common.py:465-466` in the fetcher venv). The cause-keeping work is in issue #7's own Fix and Acceptance sections, so it was asked for. The new logic goes where similar logic already lives: the wait in `backend.py` before `_request`, the address scrubbing at the server's single `_error` exit, and the detail cap in `FetchClient._failure`. Rollout is correct: the order doesn't matter, there's no data change, and rollback is redeploying the old images. I found two Major problems and four Nits.

### Major

**M1. The "log the wait" step cannot work as written, and task 3.2's check will fail.**
- **Where:** Phase 01 › tasks 1.1 ("and log the wait") and 3.2 ("the fetcher log shows the wait"); plan Summary diagram.
- **What's wrong:** The wait runs inside the fetch subprocess. That is a fresh interpreter started as `sys.executable -m mx_fetcher_yt_dlp.process` (`fetchers/yt-dlp/src/mx_fetcher_yt_dlp/process.py:38-46`). Its `_run()` (process.py:19-31) never sets up logging. The only `logging.basicConfig` call is in the server parent (`server.py:168`).
- **Evidence:** `backend.py:325` logs the wait with `logger.info(...)`. With no handler set up, Python's fallback handler only prints WARNING and above, so this INFO line is dropped in production. A unit test with `caplog` in-process will pass anyway, so the gap only shows up at task 3.2.
- **Fix:** Set up logging in `process._run` (for example `logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))`; stderr is inherited, so it reaches the container log), or log the wait at WARNING. Add a check that runs through the subprocess.

**M2. R4 and the phase Goal claim more than the design delivers: failures after streaming starts still lose their cause.**
- **Where:** Requirements › R4 ("A fetch failure's detail is logged by the fetcher at WARNING with its code, and appears in the job error message"); Phase 01 › Goal ("any fetch failure shows its HTTP status and host in the fetcher log and the job error message").
- **What's wrong:** After the first response, later ranged pieces call `_request` again (`backend.py:387`), and `_stream` can raise `timeout` or `too_large` (backend.py:296-300). A `FetchError` raised there escapes `_run`'s `for chunk in chunks` loop (process.py:30-31) as an uncaught traceback. The parent then raises a bare `RuntimeError("fetch subprocess stopped before completing the stream")` (process.py:83-84). The server re-raises once streaming has started (`server.py:69-71`) and never reaches `_error`. The core then records `fetch failed (RemoteProtocolError)` (`src/mx_transcription/workers/cpu_activities.py:220-223`). A 403 or 429 on piece 2 or later, which is plausible with issue #5's ranged reads, would again show up as an unhelpful message.
- **Fix:** The cheapest fix is to limit R4 and the Goal to failures before the media starts streaming, and add mid-stream failures to Non-goals. Otherwise, add a task for that path.

### Nit

- **N1.** Decisions › D1 / task 1.1: the 1 s margin only applies when `available_at` is still ahead (`backend.py:319-322`, where `if wait <= 0: return` comes before `wait += margin`). A format whose `available_at` passed less than 1 s ago (for example after slow JS challenge solving) gets no margin, while the measured working case was "+1 s". Comparing `available_at + margin` against `time.time()` closes this for free.
- **N2.** Phase 01 › 2.2: the plan doesn't say where the guard-text match goes relative to the transient fallback (`backend.py:132-137`). If it comes after, a message with both a refused address and a timeout pattern classifies as `timeout`. That doesn't leak the address, but it breaks R5's second Given. State that the match is checked first.
- **N3.** Phase 01 › 3.1: the check limits the fetcher's test mypy errors to 13, but the listed command `uv run mypy src` never type-checks `tests/`, so the bound isn't measured. Name the command that counts them.
- **N4.** Risks › first bullet: the mitigation is real (R2 fails fast with the wait in the detail, `backend.py:323-324`). But a `timeout` is retryable in the core (`fetch_client.py:37`), so a units change would cost every URL job its full retry budget of re-extractions before failing. Mention the bounded retry cost so it isn't missed.

### Files read
- /home/geo/develop/mx-transcription/docs/plans/2026-12-17-yt-dlp-available-at/plan.md
- /home/geo/develop/mx-transcription/docs/plans/2026-12-17-yt-dlp-available-at/phases/01-wait-and-keep-the-cause.md
- /home/geo/develop/mx-transcription/docs/plans/2026-12-17-yt-dlp-available-at/notes.md
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/backend.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/process.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/server.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/guard.py
- /home/geo/develop/mx-transcription/src/mx_transcription/workers/fetch_client.py
- /home/geo/develop/mx-transcription/src/mx_transcription/workers/cpu_activities.py
