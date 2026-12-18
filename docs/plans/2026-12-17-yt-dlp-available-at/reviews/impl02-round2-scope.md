Scope-lens review of phase 02. Diff: `git diff 5e2cc8b` on the working tree. I found 1 Major and 3 Nits. I read the code only and did not run tests or builds; the one-line check below just evaluates a format string.

R9's text containment looks sound. Every `FetchError` detail is composed by the fetcher. `_YtDlpLogger` is set on the only `YoutubeDL` in production (backend.py:279). yt-dlp 2026.12.12 sends `to_screen`, `to_stderr`, `report_warning` and `write_debug` to the logger when one is set (YoutubeDL.py:1014, 1026, 1150, 1179). `named` and `msg` are reset on every `_classify` call, and `_read` and `_request` are classified on every piece. The open problem is one deadline mismatch that R11 now exposes.

## Major

**M1 · R11 (and the README's new claim) · the fetch deadline is set in two places, so a deadline hit after streaming starts never logs a code or detail**
- **Where it's set:**
  - The parent's deadline starts when the subprocess is spawned: `call_later(timeout_sec, expire)` at /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/process.py:86.
  - The child's deadline starts later, inside `open`, after interpreter start, importing yt-dlp, reading stdin and the URL checks: `deadline = time.monotonic() + self.timeout_sec` at /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/backend.py:262.
- **Effect:** both clocks are the same monotonic clock and use the same `timeout_sec`, so the parent always fires first, by the child's startup time.
  - The child's `FetchError("timeout", "wall-time cap exceeded")` (backend.py:328) is effectively unreachable.
  - So the new handler at process.py:51-55 never sees a deadline. The parent SIGKILLs the child (process.py:77), and `chunks()` raises only `RuntimeError("fetch subprocess stopped before completing the stream")` (process.py:108).
- **Scenario:** `FETCH_TIMEOUT_SEC=1800`, and a long or throttled media is still streaming at 1800 s after spawn.
  - The parent kills the child at T+1800. The child would only have checked at about T+1800 plus its startup time.
  - The container log gets uvicorn's RuntimeError traceback. No line says `timeout`, and no detail is logged.
- **Contract:** R11 says "A fetch that fails after its headers were sent logs its code and detail at WARNING". The README addition says "The fetcher logs every failure at WARNING with its full detail, including one after streaming has started". Neither holds for this failure.
- **Not a regression:** this behaviour predates phase 02, but R11 and the README sentence are new in it.
- **Test that would expose it:** run `fetch_process` with a small `timeout_sec` (e.g. 2 s) against a media server that trickles bytes past it. Assert stderr has `fetch failed after streaming started: timeout`. Today nothing at WARNING appears.
- **Possible fixes:**
  - Have the parent log `timeout` at WARNING when `expired` is set after the headers.
  - Or start the child's deadline from a spawn time the parent passes in.
  - Or narrow R11 and the README.

## Nits

- backend.py:340-358 (R2, phase 01; out of scope, reported because the same mismatch causes it): `_wait_until_available` checks against the child's later deadline. A wait that ends between the parent's and the child's deadline (a window about as long as the child's startup) sleeps and is then SIGKILLed. That fails `timeout` with detail `fetch deadline exceeded` instead of "at once … the detail states the wait".
- backend.py:293-296 (R9/D7 detail, impl-review finding J6 reopened with new evidence): the `.1f` fix still rounds down to the limit for durations just above it. Checked: `duration=600.04` with a 600 s limit gives `duration 600s exceeds the limit`. /home/geo/develop/mx-transcription/fetchers/yt-dlp/tests/test_backend.py:419 (`test_too_long_never_rounds_down_to_the_limit`) only tries 600.4, so its name claims more than it checks. Cosmetic.
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/tests/test_server.py:546-547 (D1/J3): the new comment says lastResort "printed it at any level" without a root handler. Yet `_configure_logging` adds no root handler, and notes.md#d8 and J3 conclude urllib3's `NullHandler` stops lastResort. The assertion passes because importing yt-dlp brings in urllib3's `NullHandler`, not because of anything the fetcher does. The comment is stale and misleads a future reader; the behaviour is fine.

No other mismatches found. R10 is tested end to end through the subprocess at both INFO and DEBUG. R11 is tested both with a fake backend (J12, already accepted) and through the real `python -m` subprocess with production options (body cut short).
