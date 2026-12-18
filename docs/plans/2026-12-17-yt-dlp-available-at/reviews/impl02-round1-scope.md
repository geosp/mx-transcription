Review of phase 02 (R9, R10, R11) against the diff 5e2cc8b..working tree, scope lens. I found one Major finding and six Nits.

## Major

**M1: R11 promises no traceback for any failure after streaming starts, but the fix only handles a failed request for a later piece. A failed read of a response body still prints a traceback and logs no code or detail. (R11, D9; README claim)**
- **Location:**
  - `fetchers/yt-dlp/src/mx_fetcher_yt_dlp/process.py:48-55` catches only `FetchError`.
  - `fetchers/yt-dlp/src/mx_fetcher_yt_dlp/backend.py:401` (`while chunk := response.read(_CHUNK)` in `_media_chunks`) has no classification. It only has a `finally: response.close()`, and `_stream` (backend.py:322-334) only has a `finally`.
- **Contract:**
  - R11: "A fetch that fails after its headers were sent logs its code and detail at WARNING, prints no traceback, and still ends the stream as a failure."
  - D9 assumes "A later piece's error is already a `FetchError` (`_request`)". That holds for the request that opens a piece. It does not hold for reading that piece's body, or the body of the first response opened in `open`. Both happen after the headers are sent.
  - Risks treat uncaught exceptions as bugs ("expected failures are caught (R8, R11)"), but a dropped connection or stalled read mid-body is an expected failure.
  - README (diff, lines 26-29) says "The fetcher logs every failure at WARNING with its full detail, including one after streaming has started".
- **Evidence:**
  - In yt-dlp 2026.12.12, `RequestsResponseAdapter.read` (`.venv/.../yt_dlp/networking/_requests.py:132-157`) turns urllib3 read failures into yt-dlp `SSLError`, `IncompleteRead` or `TransportError`. None of these is a `FetchError`.
  - `_urllib.py:327ff` does the same through `handle_response_read_exceptions`.
- **Failure scenario:**
  1. A YouTube format is read in ranged pieces. The headers and some chunks have been sent.
  2. The media host resets the connection, or stalls more than `socket_timeout` (30 s), while piece N's body is being read.
  3. `response.read` raises `TransportError` (cause: urllib3 `ProtocolError` or `ReadTimeoutError`).
  4. The exception passes through `_media_chunks`, `_stream` and `_run` without being caught.
  5. Python prints a chained traceback (`TransportError`, then urllib3, then socket) to the container's stderr at any `LOG_LEVEL`, and no WARNING line with a code and detail is written.
  - The exit status is still 1, so the parent's `RuntimeError` behaviour is unchanged.
  - I did not find a signed URL in these particular messages. urllib3's read-timeout and protocol-error text names `host=` and the port, not the query. So this breaks R11's "no traceback / logs code and detail", not R9's secret property. If a future handler's read-error text carried the URL, it would leak.
- **Test that would expose it:** in the `media_server` fixture, add a handler that sends `Content-Length: 100000`, writes a few KB and closes the socket. Run it through `process._run`, either with the real `YtDlpBackend(allow_private=True)` and a ranged format, or with the R11 test's fake backend reading a real `ydl.urlopen(...)` response. Assert `"Traceback" not in stderr` and that a `fetch failed after streaming started:` line is present.
  - Possible fix: wrap `response.read` in `_media_chunks` with `except Exception as exc: raise _classify(exc, url) from exc`.

## Nits

- **`fetchers/yt-dlp/tests/test_server.py:374-411`: the R11 test is narrower than R11 and Task 2.4.** It uses a fake backend whose generator raises from `_request`, so it never runs `YtDlpBackend._stream` or `_media_chunks`, which is why M1 went unnoticed. It checks only the subprocess's `returncode == 1`. Task 2.4's Verify ("the parent still ends the stream with its `RuntimeError`") is not tested through `fetch_process` (process.py:107-108), and I found no test asserting `"fetch subprocess stopped before completing the stream"`. The parent code is unchanged, which is why this is a Nit.
- **`fetchers/yt-dlp/tests/test_server.py:330-352`: the R10 INFO test does not pin `LOG_LEVEL`.** R10's first scenario says `LOG_LEVEL=INFO`, but `test_the_fetch_subprocess_keeps_third_party_text_inside` inherits the runner's environment. Under an exported `LOG_LEVEL=DEBUG` it fails, because yt-dlp's message correctly reaches stderr at DEBUG. Setting `monkeypatch.setenv("LOG_LEVEL", "INFO")` would make the promised level explicit. The R11 test already pins it.
- **`fetchers/yt-dlp/src/mx_fetcher_yt_dlp/backend.py:118`: the fallback's type name can come from outside yt-dlp.** `named = exc` starts as the outer exception, so if the chain contains no `yt_dlp.*` exception, the fallback names that exception's type (e.g. `gaierror`, or a `requests` type). The decision log says "D7 names the last *yt-dlp* exception, so a requests type never names the cause". Only a type name can leak, not message text, and I did not confirm the path is reachable through `ydl.urlopen`, so this is a Nit.
- **`fetchers/yt-dlp/README.md` (diff, lines 27-28): one README sentence is too strong.** It says `detail` "never carries text from yt-dlp or the site". `HTTP <status> from <host>` carries a hostname taken from the response or redirect URL in yt-dlp's exception. D3 and R9's 4th scenario allow this, but the sentence claims more than the code does.
- **R10, "none of its messages": some yt-dlp warnings bypass the logger.** yt-dlp's module-level `warnings.warn` calls go to stderr through Python's warnings machinery at any `LOG_LEVEL` (`yt_dlp/networking/__init__.py:24-38` for handler import failures; `yt_dlp/utils/_utils.py:1524` for `deprecation_warning` without a printer). Their text is static plus `bug_reports_message()`, with no URLs, so the risk is minimal.
- **`ydl.to_stdout` (`YoutubeDL.py:1002-1010`) does not go through `params['logger']`.** With `logtostderr: True` it writes straight to stderr. yt-dlp reaches it through `_YDLLogger.stdout` (urllib3 records below ERROR via `_requests.py:242`, and director/impersonate messages). It is unreachable with the current options because `verbose` and `debug_printtraffic` are unset and urllib3 is held at ERROR. If either option is ever enabled, R10 would break silently. The plan's D8 notes ("`to_screen` and `write_debug` also prefer the logger") do not mention this exception.
- **Cosmetic: nested parentheses in the job error.** It now reads `fetcher refused the URL (unsupported_url: the site or its media is not supported (UnsupportedError))` (`src/mx_transcription/workers/fetch_client.py:122-124` combined with backend.py:164-165). It is well under the 300-character cap, so readability only.

## Checked and found consistent

- **Logger scope:** `_YtDlpLogger` is created once per fetch, in `open`'s opts (backend.py:279). The same `ydl` makes the later piece requests (`_media_chunks`, then `_request(ydl, …)`), so the request director's "Unexpected error" lines and `trouble()` output stay at DEBUG mid-stream too.
- **Warnings with the logger set:** `no_warnings` is bypassed (`report_warning` goes to the logger first, `YoutubeDL.py:1150`), but everything lands at DEBUG.
- **Errors still raised:** `trouble` still raises `DownloadError`, so codes are unchanged.
- **Unchanged parts:** the fetcher-side refused-address replacement at `_error`, the HTTP status-and-host detail, the `available_at` wait and the deadline paths are untouched.
- **Duration sanitizing:** the `too_long` change is consistent. yt-dlp's `sanitize_numeric_fields` already coerces `duration` on the real path.
- **JS challenge solvers:** their subprocesses capture stderr with `PIPE`, so they write nothing to the fetcher's stderr.
- **Log level and urllib3:** the child logger `mx_fetcher_yt_dlp.yt_dlp` takes the package's handler and level (process.py:22-33). urllib3's debug lines stay out at DEBUG: yt-dlp holds urllib3 at ERROR and filters request lines. This is consistent with D1 and `test_subprocess_logs_only_the_package_to_stderr`.

Files referenced:
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/process.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/backend.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/tests/test_server.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/README.md
- /home/geo/develop/mx-transcription/src/mx_transcription/workers/fetch_client.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/.venv/lib/python3.12/site-packages/yt_dlp/networking/_requests.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/.venv/lib/python3.12/site-packages/yt_dlp/YoutubeDL.py
