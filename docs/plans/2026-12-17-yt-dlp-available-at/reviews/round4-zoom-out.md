## Review of docs/plans/2026-12-17-yt-dlp-available-at (plan.md, phase 01, phase 02, notes.md)

**Verdict:** I found one Major and two Nits. The design holds up against the code and against yt-dlp 2026.12.12 as installed in `fetchers/yt-dlp/.venv`.

### Findings

**F1 · Major · plan.md › Impact › Data, and › Rollout & rollback: the "nothing needs cleaning" check is from one point in time, and the leaky build is still running**
- **The claim.** The plan says: "Jobs failed on the local deployment since phase 01 hold no fetcher detail (checked 2026-12-18: 3 jobs, none with one), so nothing needs cleaning."
- **Why the check can go stale.**
  - Phase 01 is deployed. reviews.md I20 says "fetcher and cpu-worker images rebuilt and restarted" on 2026-12-17, and Rollout says "phase 01 (live only locally)".
  - That build still has the leak. `fetchers/yt-dlp/src/mx_fetcher_yt_dlp/backend.py:145-146` returns `msg[:300]`, process.py:43 and :94 carry it across the subprocess, and `src/mx_transcription/workers/fetch_client.py:117-123` writes it into the job error.
  - So any job that fails between the 2026-12-18 check and phase 02's redeploy can hold raw yt-dlp text, redirect URLs included.
- **What the plan lacks.** Neither Rollout nor phase 02 task 3.2 repeats the check after deploying, or says what to do with any hits.
- **Fix.**
  - Re-run the job query in task 3.2 / Rollout after the fetcher is redeployed, and say how to clear or rewrite any hits.
  - Or put `main`'s fetcher back on the local deployment until PR #8 ships.

**F2 · Nit · plan.md › R10, rule sentence.** "Below the DEBUG log level, yt-dlp writes none of its messages" says the reverse of what is meant. In Python, the only level below DEBUG is NOTSET. The intent, per D8 and the scenarios, is "at any `LOG_LEVEL` above DEBUG (INFO by default)".

**F3 · Nit · plan.md › D7 and phase 02 task 2.1: "the deepest exception in the chain" has no tie-break.** The walk at backend.py:125-133 branches: from each exception it follows `__cause__`, `__context__`, `cause`, `reason`, `exc_info[1]` and `unexpected_errors`. Two cases have no single deepest exception:
- `ExtractorError('An extractor error has occurred.', cause=KeyError)` (yt_dlp/extractor/common.py:790-791) can be reached by more than one path.
- A `NoSupportingHandlers` can hold several entries in `unexpected_errors`.

One sentence naming the rule (for example, the last exception popped, or the first link followed) would make the detail deterministic. This is new evidence for G6, which chose "deepest" without saying how to break ties.

### Checked and sound (no finding)
1. **Root cause.**
   - **#7.** D1 waits as yt-dlp's own downloader does.
   - **PR #8 leak, job side.** The two `msg[:300]` fallbacks at backend.py:145-146 are the only places third-party text enters a `FetchError`. Every other detail is a fixed phrase, `_http_detail`'s status and host (backend.py:80-91), a number, or the guard's text, which `_error` replaces (server.py:220-224).
   - **PR #8 leak, stderr side.** The stderr leak comes from yt-dlp's `trouble` → `to_stderr`, so D8 fixes its cause.
2. **D8 works.** I followed every path to stderr in yt-dlp 2026.12.12:
   - `to_stderr`, `to_screen`, `report_warning`, `deprecated_feature` and `write_debug` all go to `params['logger']` when one is set (YoutubeDL.py:1012-1027, 1145-1180).
   - The request director's "Unexpected error" line goes through `_YDLLogger.error` → `report_error` (utils/_utils.py:5671-5673).
   - One path bypasses the logger: `_YDLLogger.stdout` → `to_stdout`. Its only caller here is urllib3 forwarding, and the urllib3 logger is held at ERROR unless `verbose` is set (networking/_requests.py:264-277). So nothing leaks at INFO, provided the existing `verbose` stays off and `logtostderr` stays on (backend.py:244-260).
   - `trouble` still raises `DownloadError` when a logger is set (YoutubeDL.py:1110).
3. **Simplicity and placement.**
   - The changes stay in `_classify`, the existing yt-dlp opts in `open`, and the existing `mx_fetcher_yt_dlp` handler (process.py:20-31). I saw no speculative work.
   - The `too_long` change is close to a no-op, because yt-dlp already makes `duration` numeric (YoutubeDL.py:2864-2873). It is harmless.
4. **Failure modes.**
   - Phase 02 does not change retries, timeouts or the codes the core receives.
   - An unexpected exception from an extractor (for example `TypeError`) still crashes the subprocess and prints a traceback (YoutubeDL.py:1757-1761). Risks already names this and says it is unchanged by the plan.
5. **Rollout.** Deploy order, "only the fetcher changes", no workflow code, the post-deploy token check, and rollback from `main` are all stated and match the code. The only gap is F1.

### Relevant files
- /home/geo/develop/mx-transcription/docs/plans/2026-12-17-yt-dlp-available-at/plan.md
- /home/geo/develop/mx-transcription/docs/plans/2026-12-17-yt-dlp-available-at/phases/02-keep-third-party-text-inside.md
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/backend.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/process.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/server.py
- /home/geo/develop/mx-transcription/src/mx_transcription/workers/fetch_client.py
