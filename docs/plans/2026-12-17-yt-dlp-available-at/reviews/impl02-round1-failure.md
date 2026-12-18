## Phase 02 review (failure lens): diff 5e2cc8b..working tree, R9 / R10 / R11

### What I traced

The only long-running unit is the fetch subprocess, `_run` in `fetchers/yt-dlp/src/mx_fetcher_yt_dlp/process.py`. Its parent is `fetch_process` (process.py:58-117), and `FetchResponse` (server.py:63-94) calls that.

Steps in order:
1. `_configure_logging` (process.py:22-33)
2. read the request from stdin
3. `install_guard`
4. `backend.open` (backend.py:243-315):
   - URL check
   - `SingleMediaDL(opts)`, which now passes `logger=_YtDlpLogger()`
   - `extract_info`
   - duration check (`too_long`)
   - `_select_format`
   - `_wait_until_available`, which sleeps
   - first `_request`
5. print the head JSON
6. chunk loop through `_stream` (backend.py:318-334), which drives `_media_chunks`. That loop does `response.read` at backend.py:401 and later-piece `_request` calls at :416.
7. exit

Nothing is persisted. Each fetch is a fresh process with no shared key or id, so overlapping runs share nothing. A retry is a new extraction (core retry rules are unchanged). A cancel or the deadline sends SIGKILL to the process group (process.py:74-86, 111-117), which works the same while the subprocess is sleeping in `_wait_until_available`. The real question is what a death or exception at each step prints to stderr, which is the container log, and what the parent sees. I checked yt-dlp 2026.12.12 and urllib3 2.8.0 in `fetchers/yt-dlp/.venv`.

### Findings

**F1 · Major · R11, D9, README.** A failure while *reading* the body after streaming starts still prints a traceback, with no WARNING code or detail.
- **Where:** `/home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/backend.py:400-405` and `/home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/process.py:48-55`.
- **Scenario:**
  1. A YouTube fetch is streaming. Mid-piece, the media host resets the connection, the 30 s socket read timeout fires, or the body ends short of Content-Length. This can happen on the first piece or a later one.
  2. `response.read(_CHUNK)` raises yt-dlp's `TransportError` or `IncompleteRead`. yt-dlp's `RequestsResponseAdapter.read` (`yt_dlp/networking/_requests.py:132-157`) converts every urllib3 read error into one of those.
  3. Neither is a `FetchError`, because only `_request` classifies (backend.py:375-378). So `except FetchError` at process.py:51 misses it.
  4. The process dies through `sys.excepthook` and prints a chained traceback (TransportError, then ProtocolError or ReadTimeoutError).
- **What breaks:** R11 says "A fetch that fails after its headers were sent logs its code and detail at WARNING, prints no traceback". The README now says the fetcher logs every failure at WARNING "including one after streaming has started". Neither holds here. These are expected network failures, not the bugs that Risks says may still crash.
- **Secrets:** the text I found holds a host, not a query (urllib3's `HTTPSConnectionPool(host=…): Read timed out.`). So this breaks R11 and the README, and leaks no secret that I can show.
- **Test that would expose it:** a `_MediaHandler` path that sends a 206 whose `Content-Length` is larger than the bytes it writes before closing. Fetch it through the real subprocess, then assert no `Traceback` in stderr and a `fetch failed after streaming started: timeout (temporary origin failure)` line.
- **Possible fix:** classify read errors in `_media_chunks`, for example by wrapping `response.read` in `except Exception as exc: raise _classify(exc, url) from exc`.

**F2 · Major · R11, D1, task 2.4.** The new WARNING line bypasses the configured handler in production, and the R11 test cannot see this.
- **Where:** `/home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/process.py:19, 54, 120-121`.
- **Scenario:**
  1. The parent starts the subprocess as `python -m mx_fetcher_yt_dlp.process` (process.py:62-65). Under `-m` the module runs as `__main__`, so `logger = logging.getLogger(__name__)` is the `__main__` logger.
  2. `_configure_logging` puts the handler only on `mx_fetcher_yt_dlp` and sets `propagate=False` (process.py:30-33). Nothing configures root.
  3. So the record from process.py:54 falls through to Python's `logging.lastResort`. That handler is fixed at WARNING and has no formatter.
- **Wrong outcome:** stderr gets a bare `fetch failed after streaming started: unavailable (...)`, without the `WARNING:mx_fetcher_yt_dlp.process:` prefix every other fetcher line carries. `LOG_LEVEL` does not govern the line. D1 says the subprocess "logs the `mx_fetcher_yt_dlp` logger only", and this line is not on it.
- **Why the test passes:** `test_a_failure_after_streaming_starts_logs_without_a_traceback` (`/home/geo/develop/mx-transcription/fetchers/yt-dlp/tests/test_server.py`, the R11 test) imports `mx_fetcher_yt_dlp.process` and calls `_run()`, so `__name__` is the package path there. It asserts the prefixed line, which production never prints.
- **Test that would expose it:** in the script, patch `mx_fetcher_yt_dlp.backend.YtDlpBackend`, then call `runpy.run_module("mx_fetcher_yt_dlp.process", run_name="__main__")`, and assert the prefixed line.
- **Fix:** `logging.getLogger("mx_fetcher_yt_dlp.process")`.

### Nits

- **`process.py` chunk loop, BrokenPipeError:** a `BrokenPipeError` from `sys.stdout.buffer.write` still prints a traceback. This happens when the server process dies without killing the child; `start_new_session=True` keeps the child alive in that case. The traceback holds no third-party text, so it is a Nit, but it is still a traceback after the headers (R11).
- **Parent traceback, `server.py:85-94` with `process.py:107-108`:** every mid-stream failure still ends in the parent's `RuntimeError("fetch subprocess stopped before completing the stream")` escaping the ASGI app. Uvicorn then logs "Exception in ASGI application" with a traceback in the same container log. R11's "prints no traceback" is about the fetch, and the plan keeps the parent's handling "as today", so it is a Nit. Operators will still see a traceback per mid-stream failure.
- **urllib3 warnings reach stderr, pre-existing, D1 and the phase Goal:** urllib3 WARNINGs go to stderr through `logging.lastResort`, because root has no handler in the subprocess. `urllib3/connection.py:643-648` logs `Failed to parse headers (url=<full URL, query included>)` with `exc_info=True` for any response with malformed headers. A redirect target or media host can send those, so a signed or redirect query can reach the container log at INFO. That contradicts D1's "urllib3 never logs signed URLs". It is outside the diff, and R10 covers yt-dlp's messages only.
- **`test_the_fetch_subprocess_keeps_third_party_text_inside`, test_server.py:** the R10 INFO check never pins `LOG_LEVEL=INFO`. It inherits the caller's environment, so a developer with `LOG_LEVEL=DEBUG` exported gets a false failure.
- **R11 test and `test_a_media_request_error_keeps_the_signed_url_out_of_the_detail`, test_server.py:** both use `YoutubeDL({"quiet": True})`, not production's options with `_YtDlpLogger`. They therefore don't show that the production ydl keeps the director's messages off stderr on a mid-stream request error.
- **`test_an_unsupported_page_keeps_the_submitted_query_out_of_the_detail`, test_server.py:** R9 scenario 1 (secret in the submitted URL) is checked only at the backend level. It is not checked through the subprocess response, the WARNING log or stderr, as scenario 2 is.
- **`/home/geo/develop/mx-transcription/fetchers/yt-dlp/README.md` "Failure" paragraph:** it says detail "never carries text from yt-dlp or the site". Under D3, `HTTP <status> from <host>` carries the site-chosen hostname, for example a redirect target's host. The wording overstates.
- **`backend.py:293`:** `f"duration {float(duration):.0f}s exceeds the limit"` rounds a value like 600.4 against a 600 s limit to "duration 600s exceeds the limit". That is misleading, though harmless.
- **`/home/geo/develop/mx-transcription/docs/plans/2026-12-17-yt-dlp-available-at/plan.md`, Phases table:** it shows phase 02 at `0/8`, while the phase file has 7 of 8 tasks checked. Task 3.3 is still open, as expected.

No findings on R9 detail composition beyond the above. In `_classify`, third-party text now only chooses the code (backend.py:154-165), and the `named` walk can only emit a type name. No findings on R10 for yt-dlp's own channels: `to_screen`, `to_stderr`, `report_warning`, `write_debug` and `deprecated_feature` all go to the logger when one is set (`yt_dlp/YoutubeDL.py:1012-1029, 1145-1182`). The JS-runtime subprocesses pipe their stderr (`yt_dlp/extractor/youtube/jsc/_builtin/node.py:46`, `bun.py:145`).
