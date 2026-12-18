Phase 02 implementation review (failure lens): diff 5e2cc8b..working tree, fetcher only. I found one Major and two Nits.

How I traced it: I followed the fetch subprocess `_run` (fetchers/yt-dlp/src/mx_fetcher_yt_dlp/process.py:36-55) through every step in order: `_configure_logging`, the stdin JSON read, `install_guard`, `backend.open` (urlsplit/check_host, deadline set at backend.py:262, `SingleMediaDL(opts)` with `_YtDlpLogger`, `extract_info`, `_wait_until_available` sleep, first `_request`), printing the head, then the chunk loop through `_stream`, `_media_chunks`, `_read` and `_request`, and finally the new `except FetchError` that logs and calls `sys.exit(1)`. On the parent side I followed `fetch_process` (process.py:59-117) and `FetchResponse` (server.py:63-94). I checked yt-dlp 2026.12.12's logger routing against the source: `to_screen`, `to_stderr`, `report_warning`, `write_debug` and `deprecated_feature` all go to the logger when one is set (YoutubeDL.py:1014, 1026, 1150, 1163, 1179), so H8 was rightly contested. `trouble` still raises `DownloadError` after logging.

Restart and partial-state cases:
- **No persisted state:** the fetcher keeps none. Each fetch is a fresh subprocess, and the core retries a mid-stream failure as a transport error with a fresh extraction, as before.
- **Failure mid-stream:** a `FetchError` from `_read`, `_request` or `_stream` finishes the generator first. `_media_chunks`' `finally response.close()` and `_stream`'s `finally ydl.close()` run before `_run` logs and exits 1. Bytes already written are flushed at exit (pinned by `result.stdout.endswith("first piece")`).
- **Cancellation or client disconnect:** these SIGKILL the process group (process.py:74-77, 111-113), including during the `available_at` sleep. No log is written, and none is needed because nothing failed.
- **Overlapping runs:** nothing is shared beyond the class-level logger, which is thread-safe.

---

**Major: R11 / README. A fetch that fails mid-stream on the deadline logs no code or detail, but the new README says every failure is logged.**

- **Where:** process.py:86 and 104-108; backend.py:262 and 327-328; fetchers/yt-dlp/README.md (new text: "The fetcher logs every failure at WARNING with its full detail, including one after streaming has started").
- **Why it happens:** the parent starts its deadline timer as soon as `create_subprocess_exec` returns (process.py:86). The subprocess sets its own deadline only after importing yt-dlp, reading stdin, installing the guard and resolving DNS in `check_host` (backend.py:255-262). Its deadline is therefore always later than the parent's, so the parent's SIGKILL always fires first. As a result:
  - `_stream`'s `FetchError("timeout", "wall-time cap exceeded")` (backend.py:328) practically never fires.
  - The new `except FetchError` in `_run` never sees a deadline failure.
  - The parent's `chunks()` sees EOF and then a -9 exit, and raises the generic `RuntimeError("fetch subprocess stopped before completing the stream")`. That error looks the same as a crash, and `expired` is never logged.
- **Failure scenario:** `FETCH_TIMEOUT_SEC=1800`, and the media host trickles bytes slowly after the headers were sent. At 1800 s the subprocess is killed. The container log has only uvicorn's RuntimeError traceback and no "fetch failed after streaming started: timeout" line. This contradicts R11's "A fetch that fails after its headers were sent logs its code and detail at WARNING" and the README sentence above. An operator can't tell a deadline from a crash.
- **This predates the diff:** the README claim and the general R11 wording are new; the parent's behaviour is not.
- **Fix:**
  - Either: in `chunks()`, when `expired` is set, log `fetch failed after streaming started: timeout (fetch deadline exceeded)` at WARNING before raising.
  - Or: narrow the README and R11 to failures the subprocess itself raises.
- **Test that exposes it:** `fetch_process(request, timeout_sec=2, allow_private=True)` against a handler that sends headers plus a few bytes, then sleeps past 2 s. Assert that capfd/caplog contain `fetch failed after streaming started: timeout`.

---

**Nits:**
- **backend.py:293-296 (R9/D7, impl review J6):** `f"duration {float(duration):.1f}".removesuffix(".0")` can still round to the limit. For example, duration 600.04 with a 600 s limit prints "duration 600s exceeds the limit". J6's fix and its test (600.4) don't cover values within 0.05 of the limit. This is cosmetic: the code stays `too_long`, but the message contradicts itself.
- **fetchers/yt-dlp/README.md (R4):** the wording changed from "logs every failure it returns this way" to "logs every failure". Request-validation replies (`_bad_request`, server.py:114-115) are not logged, and R4 excludes them. This is a wording overclaim only; the code matches R4.

---

I found nothing else. The `_classify` walk, the `_YtDlpLogger` routing, `_read`'s classification and the `_run` handler match R9, R10, D7, D8 and D9. Items already decided in the brief were not re-raised.

Files reviewed:
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/process.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/backend.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/server.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/README.md
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/tests/test_server.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/tests/test_backend.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/.venv/lib/python3.12/site-packages/yt_dlp/YoutubeDL.py
