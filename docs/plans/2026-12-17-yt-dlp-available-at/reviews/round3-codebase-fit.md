I reviewed phase 02 in depth. Phase 01 is marked done and passed its implementation review; I spot-checked its claims against HEAD (5e2cc8b) and they hold.

## What checks out
- **Phase 01 code matches the plan.**
  - `_http_detail`, `_classify` walking `unexpected_errors`, `open` classifying `RequestError`, and `_wait_until_available` with `math.isfinite`: `fetchers/yt-dlp/src/mx_fetcher_yt_dlp/backend.py`.
  - `_configure_logging` and the subprocess sending `detail`: `process.py`.
  - `REFUSED_DETAIL` and the WARNING log in `_error`: `server.py`.
  - `_DETAIL_MAX = 300` and the known-code check: `src/mx_transcription/workers/fetch_client.py:28,122`.
- **The yt-dlp 2026.12.12 citations in notes.md hold** (checked in `fetchers/yt-dlp/.venv/.../yt_dlp`):
  - `UnsupportedError` builds `Unsupported URL: {url}` (`utils/_utils.py:1023-1027`).
  - The generic extractor follows a redirect and raises with the target (`generic.py:844-849,980`).
  - `report_error(str(e))` (`YoutubeDL.py:1755-1756`).
  - `to_stderr` goes to `logger.error` when a logger is set (`YoutubeDL.py:1026-1027`).
  - `trouble` raises `DownloadError` whether or not a logger is set (`YoutubeDL.py:1110`).
  - The request director's logger is `_YDLLogger(self)` (`YoutubeDL.py:4354`), so its "Unexpected error" line also reaches the logger.
- **D8 works as described.** The other output paths also prefer the logger: `report_warning` (1150), `deprecated_feature` (1163-1165, through `to_stderr`), `write_debug` (1179) and `to_screen` (1014).
- **The phase 02 Verify steps are testable.** `fetch_process` does not redirect the subprocess's stderr, so `capfd` can capture it. The existing subprocess tests already use `allow_private=True` against local servers (`tests/test_server.py:324-352`).
- **No ADRs or guidance files apply.** Phase 02 changes no workflow code or schema.

## Findings

**Major: Decisions › D7 + D8 (and R9, R10). Phase 02 leaves no record of yt-dlp's own reason for a non-HTTP failure, and Risks doesn't say so.**
- **What changes:** after phase 02, yt-dlp's message is gone from all three places it can reach today:
  - the job, because D7 replaces it with a fixed phrase per code;
  - the fetcher's failure log, because R9 forbids it there;
  - the subprocess's stderr, because D8 uses "a logger that drops them".
- **Why it matters:** today yt-dlp's `ERROR: ...` line reaches the container log. Notes.md#d7 confirms this: "yt-dlp printed `ERROR: Unsupported URL: …` to stderr. The stderr line predates PR #8".
- **The type name barely helps:** the only diagnostic left is "the name of the yt-dlp exception type". Most YouTube refusals, such as a private video, age or sign-in checks, geo blocks and "Video unavailable", reach `report_error` as `ExtractorError` (`YoutubeDL.py:1755`). They would all read the same, e.g. `unavailable ... (ExtractorError)`.
- **It repeats the problem the plan set out to fix:** Why says "The cause was lost on the way … Finding the 403 took a reproduction inside the container". Under phase 02 that becomes true again for every non-HTTP failure.
- **Not considered:** D8 only rejected "discarding the subprocess's whole stderr" and "filtering by pattern". It did not consider an opt-in channel, for example sending yt-dlp's messages to a `mx_fetcher_yt_dlp` child logger at DEBUG, off at the default `LOG_LEVEL=INFO`.
- **Fix:** either add such a channel as a decision, or record the loss of diagnostics under Risks so it is an accepted trade-off.

**Nit:** Phase 02 › task 2.1 / D7. "plus the yt-dlp exception type's name" doesn't say which exception in the chain to name.
- `_classify` usually receives a `DownloadError`, but D7's example names the inner `UnsupportedError` (found via `exc_info`).
- The chain can also end in a non-yt-dlp exception, such as an `OSError` or the guard's error.
- Without a rule, naming `DownloadError` every time would satisfy the task and carry no information.

**Nit:** Phase 02 › task 2.1. "`too_long` prints the parsed duration" sits under "`_classify` …", but `too_long` is raised in `YtDlpBackend.open` (`backend.py`: `raise FetchError("too_long", f"duration {duration}s exceeds the limit")`), not in `_classify`. The task points the implementer at the wrong function.

**Nit:** Phase 02 › task 2.1. "a fixed phrase per code" clashes with codes that already have several fixed phrases. In `_classify`, `unavailable` has `"certificate verification failed"` besides the fallback, and `timeout` has `"temporary origin failure"` besides HTTP 5xx/408/429. The task should say only the `msg[:300]` fallbacks (`backend.py`, the last two returns of `_classify`) are replaced.

**Nit:** plan.md frontmatter disagrees with the Decision log and reviews.md.
- It says `status: implemented` and `approved: 2026-12-17` while phase 02 is `draft` at 0/7 and the Decision log says "design review due again".
- It says `design_review: { status: changes-requested, rounds: 2 }`, but reviews.md records round 2 as `passed`.
- The phase 02 frontmatter (`approved: null`) still gates the work, so this is bookkeeping only.

**Nit:** Phase 02 › task 3.2. It rebuilds the cpu-worker image, but phase 02 changes only `fetchers/yt-dlp/` (Goal: "codes, statuses, retries … stay as phase 01 left them"). The rebuild is harmless but unneeded.

## Relevant files
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/backend.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/process.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/server.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/tests/test_server.py
- /home/geo/develop/mx-transcription/src/mx_transcription/workers/fetch_client.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/.venv/lib/python3.12/site-packages/yt_dlp/YoutubeDL.py
