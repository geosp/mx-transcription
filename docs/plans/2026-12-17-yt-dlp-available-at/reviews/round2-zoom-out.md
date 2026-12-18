Design review round 2 (zoom out): /home/geo/develop/mx-transcription/docs/plans/2026-12-17-yt-dlp-available-at/

I found no Blockers and no Majors. There are 3 new Nits below.

**What the five questions found**
1. **Root cause.** The plan fixes the cause. The fetcher requested media before the format's `available_at`. The wait in `_wait_until_available` (backend.py:309-326, called at :279 before the first `_request`) copies what yt-dlp's own downloader does. Task 1.1 adds the missing margin for the "0.5 s past" case: today `if wait <= 0: return` at backend.py:320 skips the margin.
2. **Simplicity.** Nothing is built for an unstated need. R5 and R8 were asked for in the round-1 decisions. Task 1.2 (logging in the subprocess) is the smallest way to make the wait's INFO line visible.
3. **Placement.**
   - The wait is in the backend, next to `_piece_size` and `_request`.
   - Address scrubbing is at the server's `_error` (server.py:200-203), which already normalizes codes.
   - The cap is in `FetchClient._failure` (fetch_client.py:112-124), where code mapping lives.
4. **Failure modes.** These hold:
   - Each fetch runs in its own subprocess, so overlapping fetches each sleep on their own.
   - The core's `HeartbeatPacemaker` keeps beating while it waits for headers (cpu_activities.py:157).
   - The parent's kill timer (process.py:62) still bounds a wait.
   - A retry re-extracts, so it gets a fresh `available_at`.
   - Steps are safe to run twice: no state is written before the stream.
5. **Rollout.** Either deploy order is safe, there is no data migration, and rollback is redeploying the old images. The image installs yt-dlp from the lock (Dockerfile `uv sync --locked`; uv.lock:918-919 pins 2026.12.12), so the yt-dlp internals D6 depends on cannot move when the image is rebuilt.

I agree with round-2 codebase-fit findings 1 (R8 vs a refusal on a later piece), 3 (`LOG_LEVEL=DEBUG` turns on urllib3 logging, which writes signed URLs to the log) and 10 (an old fetcher's detail is not always its code). I don't repeat them below.

**New findings (all Nits)**

- **Nit, plan.md › Risks › 1.** "R2 fails fast … not a hang" only holds when a bad `available_at` is beyond the remaining deadline. A changed meaning that gives a wait under `FETCH_TIMEOUT_SEC` (up to 1800 s) sleeps that long, then probably gets a 403. `_wait_until_available` has no cap below the deadline (backend.py:319-326). Either say this in the risk or add a maximum wait. yt-dlp itself has no cap, so leaving it as is can be defended.

- **Nit, plan.md › Decisions › D6.** If `open` also classifies `RequestError` (today it does only `DownloadError`, backend.py:283-285), a `NoSupportingHandlers` from extraction that is not a guard refusal changes retry behaviour:
  - Today it crashes the subprocess and the core retries it (`fetcher returned 500`, fetch_client.py:118-119).
  - After D6, `_classify` finds a transient error in `unexpected_errors` and returns `timeout`, which is still retried. Otherwise it falls back to the message (backend.py:138-140), and `unavailable` or `unsupported_url` are not retried.

  That partly contradicts D6's own reason for rejecting "catching every exception in `open` (would hide bugs as `unavailable`)": a handler bug kept in `unexpected_errors` now gets exactly that treatment. It is acceptable, because the failure is logged at WARNING and yt-dlp prints the unexpected error to stderr. D6 should say so in one sentence.

- **Nit, plan.md › Rollout & rollback.** It says to redeploy "the core (API and cpu worker)". Only the cpu-worker image runs `FetchClient` (used in `src/mx_transcription/workers/cpu_activities.py` and `cpu_main.py`; the images are separate in deploy/docker-compose.yml:137 and :166). Redeploying the API does no harm but is not needed. The cpu worker also hosts workflows, and the change touches activity code only, no workflow code. One line saying that in-flight jobs survive the redeploy would complete the section.

Files read:
- /home/geo/develop/mx-transcription/docs/plans/2026-12-17-yt-dlp-available-at/plan.md
- /home/geo/develop/mx-transcription/docs/plans/2026-12-17-yt-dlp-available-at/phases/01-wait-and-keep-the-cause.md
- /home/geo/develop/mx-transcription/docs/plans/2026-12-17-yt-dlp-available-at/notes.md
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/backend.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/process.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/server.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/guard.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/Dockerfile
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/README.md
- /home/geo/develop/mx-transcription/src/mx_transcription/workers/fetch_client.py
- /home/geo/develop/mx-transcription/src/mx_transcription/workers/cpu_activities.py
- /home/geo/develop/mx-transcription/src/mx_transcription/workers/workflows.py
- /home/geo/develop/mx-transcription/deploy/docker-compose.yml
