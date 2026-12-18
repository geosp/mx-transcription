Review of /home/geo/develop/mx-transcription/docs/plans/2026-12-17-yt-dlp-available-at (plan.md, phases 01 and 02, notes.md), checked against the fetcher code and yt-dlp 2026.12.12 installed in /home/geo/develop/mx-transcription/fetchers/yt-dlp/.venv.

I confirmed the plan's claims about the code, and they hold:
- `_classify`, `_http_detail`, `_wait_until_available`, `_request` and the `open` except-clause are in backend.py.
- `_configure_logging` and the detail sent across the subprocess are in process.py.
- `_error`/`REFUSED_DETAIL` are in server.py; `FetchClient._failure` with `_DETAIL_MAX = 300` is in fetch_client.py.
- The two `msg[:300]` fallbacks are at backend.py:145-146, and `too_long` formats the site's raw value at backend.py:273.
- The notes' yt-dlp citations check out: `UnsupportedError` at utils/_utils.py:1023-1027, generic.py:844-849 and 980, YoutubeDL.py:1093/1110/1755, `network_exceptions = (HTTPError, TransportError)`, `NoSupportingHandlers.unexpected_errors`, and the logger routing in `to_screen`/`to_stderr`/`report_warning` at YoutubeDL.py:1014-1029 and 1150. The request director logs through `_YDLLogger` into `report_error(is_error=False)`, so D8's logger catches that line too. `trouble` still raises `DownloadError` when a logger is set.
- `ruff format --check` (new in phase 02 task 3.1) passes today in both projects. The task counts (12 and 7) match the phase files. No guidance files or ADRs were given.

## Major

**M1 · plan.md › Risks, 5th bullet, and Phase 02 › Goal: tracebacks from mid-stream failures are an expected path, not a bug, and they can put signed media URLs in the container log at INFO.**
- **What the plan says:** "A fetch subprocess that crashes on an unexpected exception prints Python's traceback, with that exception's text, to stderr → unchanged by this plan; such crashes are bugs." Phase 02's Goal adds that no yt-dlp exception text leaves a failed fetch and yt-dlp's messages reach stderr only at DEBUG.
- **What the code does:**
  - `_run` wraps only `backend.open` in `try`. The streaming loop at /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/process.py:46-47 has no handler.
  - So every failure after the headers prints a full chained traceback to the inherited stderr, whatever `LOG_LEVEL` is: `too_large`, the wall-time `timeout`, an empty range, or a later piece's `_request` failure.
  - For a later piece, backend.py:396 calls `_request`, which does `raise _classify(exc, url) from exc` (backend.py:358). The traceback therefore also prints the chained yt-dlp exception.
- **How a signed URL gets in:** a connection failure on that next ranged request takes this path:
  1. requests raises `ConnectionError(MaxRetryError)` (requests/adapters.py:729).
  2. urllib3 builds that message as `f"Max retries exceeded with url: {url} ..."` (urllib3/exceptions.py:100), and `url` is the path and query.
  3. yt-dlp wraps it as `TransportError(cause=e)` (yt_dlp/networking/_requests.py:348), whose message is `str(cause)` (networking/exceptions.py:20-21).

  The result is the `/videoplayback?...sig=...` query in the container log at INFO. D1 exists precisely to keep that out ("urllib3 never logs signed URLs").
- **Why this is not the non-goal:** the Non-goal about mid-stream failures covers only the channel to the job. It doesn't cover this stderr path.
- **Fix:** either catch `FetchError` (and the yt-dlp request errors) around the chunk loop in `_run`, log the composed code and detail, and exit non-zero without a traceback; or state the exposure correctly under Risks and Non-goals.

## Nits

- **Phase 02 › task 1.1, Verify:** on the base commit the leaked detail is lowercased (backend.py:136, `msg = str(exc).lower()`, then `msg[:300]`). A test asserting an uppercase secret such as the notes' `REDIRECT-SECRET-123` is absent from the response or WARNING log passes on base instead of failing. Use a lowercase secret or compare case-insensitively.
- **plan.md › Requirements › R10:** "Below the DEBUG log level" reads backwards. In Python, INFO (20) is above DEBUG (10). The scenarios mean "at any level above DEBUG".
- **plan.md › R10 and notes.md › D8:** "receives every message it would print" / "writes none of its messages" overstates it. `deprecated_feature` writes to stderr even when a logger is set (YoutubeDL.py:1162-1165). Its texts are fixed (Python version, cookie-header warnings), so nothing leaks, but the absolute wording is wrong.

Already-decided items: none raised again.
