## Impl review: phase 01 of 2026-12-17-yt-dlp-available-at (diff from f189bae)

I found no Blockers and no Majors. The code keeps R1 to R8 on the main paths, and each requirement has a test that would fail without its change. All the findings below are Nits: edge windows, untested wiring, and observability gaps. Several are acceptable by the plan's own design, and each says why. I ran nothing. Task 3.1's lint, type and test results are taken on trust.

### 1. Promises, the code that enforces them, and the test that fails without it

| Promise | Enforced at | Test that fails without it |
| --- | --- | --- |
| R1 4.5 s ahead: waits to `available_at` + 1 s | backend.py:284, 316-332 | test_backend.py `test_media_is_requested_only_once_the_format_is_available` (slept == 5.5, `requested_at[0] >= available_at+1`; `_LateYdl` answers 403 before `available_at`) |
| R1 0.5 s past: waits the remaining 0.5 s | backend.py:326-327 (margin 46) | `test_a_format_that_just_became_available_still_gets_the_margin` |
| R1 missing, or over 1 s past: no wait | backend.py:323-328 | `test_a_format_already_available_is_requested_at_once` [-2.0, None] |
| R2 wait past the deadline gives `timeout` with the wait, no sleep, no request | backend.py:329-330. It re-raises through backend.py:286-292 because FetchError is not in the classified tuple | `test_a_wait_past_the_deadline_fails_as_timeout` |
| R3 403 gives `unavailable`, `HTTP 403 from <host>` | backend.py:79-90, 111-116 | `test_a_refused_media_request_names_the_status_and_the_media_host`, plus test_server `test_subprocess_keeps_the_cause_of_a_refusal` |
| R3 429 gives `timeout`, `HTTP 429 from <host>` | backend.py:114-115 | `test_classify_keeps_the_status_of_a_transient_http_error` |
| R4 WARNING log with code and full detail | server.py:109 | `test_subprocess_keeps_the_cause_of_a_refusal` (caplog) |
| R5 fixed text, address only in the log | server.py:52, 110 | `test_a_refused_address_never_leaves_the_fetcher` |
| R6 300-character cap | fetch_client.py:28, 117 | test_fetch_media.py `test_client_caps_the_fetcher_detail` |
| R7 `code: detail` in the message | fetch_client.py:121-124 (the message travels via cpu_activities.py:218-219 and workflows.py:107-110) | `test_client_keeps_the_fetcher_detail`, and `test_definitive_refusal_is_not_retryable` line 344 |
| R8 refused redirect during extraction | backend.py:131 (`unexpected_errors`), 290 (`RequestError`) | `test_a_refused_redirect_during_extraction_is_refused_address` |
| R8 refused media host | backend.py:131, 355 | `test_a_refused_media_host_is_refused_address` |
| R8 not retried by the core | fetch_client.py:33 (already there) | `test_client_maps_fetcher_codes` refused_address row. It would also pass before the diff. |
| D1 subprocess logs only the package, to stderr | process.py:20-31 | `test_subprocess_logs_only_the_package_to_stderr` |
| D2, D3, D4, D6 | as above | as above |
| D5 skip a detail equal to the code | fetch_client.py:122 | none (see N4) |
| Task 3.3 no `Co-Authored-By` | commit 2e8b050 | checked: no trailer |

### 2. Universal claims, checked at every place they apply
- **R1 "never … before":** the first media request at backend.py:285 is the only one that comes before the wait. Later pieces (backend.py:393) come after it. yt-dlp tests formats only for new-upload `m3u8_native` (yt_dlp `_video.py:4729`), which `_select_format` never picks. **OK.**
- **R3 "the detail of an HTTP failure":** the `_classify` HTTP branch keeps the rule. The message fallbacks break it (N1).
- **R4 "every failure … before streaming":** both FetchError exits use `_error` (server.py:79, 123). A subprocess crash bypasses it (N6).
- **R5 "only the fixed detail":** the only exit is `_error`, and no other code's detail carries guard text. In `NoSupportingHandlers`, the message gives only a count (yt_dlp `networking/exceptions.py:43-48`). **OK.**
- **R8 "during extraction or the first media request":** both paths are covered and tested. **OK.**

### 3. Findings (all Nits)

- **N1** (R3) backend.py:137-145: when the exception chain is missing, an HTTP failure gets the detail `temporary origin failure` (5xx/429/408) or the raw message `msg[:300]` (403). It does not get `HTTP <status> from <host>`. Example: an extractor that drops the chain on a page 403 yields `unavailable` with yt-dlp's message text. This is a Nit because the plan treats chain loss as rare and the fallback was already there.
- **N2** (R3, task 2.1) backend.py:82: the `url` fallback that `_request` passes is never exercised. Every test HTTPError carries `response.url`. A regression in the fallback would go unseen. To expose it, raise an HTTPError with no URL through `_request`.
- **N3** (R3, observability) test_backend.py `_MediaYdl.extract_info`: the format URL `{URL}/a.webm` has the same host as the page (`upload.example.org`). So the "media host" test cannot tell the media host from the page host, which is the distinction D3 exists for. Fix: give the format a separate host.
- **N4** (D5) fetch_client.py:122: no test covers a detail equal to the code. Removing `detail != code` would produce `(unavailable: unavailable)` and every test would still pass.
- **N5** (D1, task 1.1) backend.py:331: no test asserts the wait is logged. Separately, `test_subprocess_logs_only_the_package_to_stderr` calls `_configure_logging` directly, so removing the call at process.py:35 (`_run`) leaves every test green. Both rest on manual task 3.2 alone.
- **N6** (R4, D4) process.py:282-283 and server.py:89-90: a subprocess that dies before sending headers, from any non-FetchError exception, becomes a `RuntimeError` and a 500 outside `_error`. There is no WARNING line with a code. D4 says that crash is "gone with R8", and it is for guard refusals, but the path remains for other bugs. This is a Nit because a 500 with no code arguably is not a "failure the fetcher returns", and uvicorn logs the traceback.
- **N7** (R2, D2) backend.py:242 vs process.py:270: the subprocess timer starts before the interpreter starts, yt-dlp imports and `check_host` runs, so it fires before the backend's deadline. A wait that ends inside that gap of a few seconds sleeps and is then killed. The detail is `fetch deadline exceeded`, not the wait, which contradicts "fails at once … with the wait in its detail". Separately, a wait that ends just before the deadline leaves no time to stream, and fails mid-stream, which is the "sleeping anyway" outcome D2 rejects. This follows notes.md#d1's design ("set when `open` starts"), so it is a Nit.
- **N8** (R5) no core-side test feeds a `refused_address` response and asserts the job message names no address. The core relays the fixed text verbatim, so this is low risk.
- **N9** (R5, observability) `test_a_refused_address_never_leaves_the_fetcher` uses the in-process backend through `client_for`. The subprocess path (guard text in the JSON detail at process.py:39, then rebuilt at process.py:90, then `_error`) is never exercised with `refused_address`. The subprocess tests run with `allow_private=True`. It shares `_error`, so the risk is low.
- **N10** (R5) backend.py:237-238: a `check_host` refusal logs `invalid or refused host` without the address. R5's "the fetcher log does" applies only when the detail names the address, so this is consistent. Noted because operators lose the IP for refusals at the first hop.
- **N11** (D5, R7) fetch_client.py:121-123: a fetcher reply with no code now shows its detail. For example, the 401 from server.py:104 gives the API client `fetcher refused the URL (401: missing or invalid fetch API key)`, so fetcher misconfiguration becomes visible to API clients. The 503 path is unaffected because it has no code and returns `fetcher returned 503`.
- **N12** (R4) server.py:108-109: an unknown code is logged after it is mapped to `unavailable`, so the original code is lost from the log line. R4 says "its code", which is ambiguous here.
- **N13** (reuse, task 2.2) backend.py:353-354 duplicates backend.py:107-110: both turn `RefusedAddressError` into `FetchError("refused_address", str(exc))`. After this diff, `_request`'s own check is redundant with `_classify`. If someone changes one branch's detail text, the two paths drift apart.
- **N14** (reuse, task 2.2) the new `refusing_guard` fixture (test_server.py:188-204) and test_guard.py:80-93 both hand-roll guard install and restore. The test_guard copy still restores only `connect`, which is the leak the plan flagged. Neither is in a shared fixture. There is no `conftest.py` in fetchers/yt-dlp/tests.
- **N15** (reuse, D1) process.py:26 reads `LOG_LEVEL` with `.upper()`, while server.py:173 uses `basicConfig(level=os.environ.get("LOG_LEVEL"))` without it. The two parsers of one variable already disagree (`debug` is rejected by the server and accepted by the subprocess). This is harmless today because the server fails first. Reusing a core logging helper is not possible: src/mx_transcription/logging_config.py:40 is the core's, and the fetcher is isolated.
- **N16** (reuse) fetch_client.py:28 `_DETAIL_MAX = 300` next to backend.py:144-145 `msg[:300]` and repositories.py:44 `MAX_ERROR_CHARS = 2000`: three separate caps on one error path. They are in separate projects, so this is noted only.
- **N17** (task 2.7) server.py:7-8: the module docstring still describes the error as `JSON {"code": ...}`, without `detail`. The README was updated.

### Files reviewed
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/backend.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/process.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/server.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/tests/test_backend.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/tests/test_server.py
- /home/geo/develop/mx-transcription/src/mx_transcription/workers/fetch_client.py
- /home/geo/develop/mx-transcription/tests/test_fetch_media.py
- /home/geo/develop/mx-transcription/tests/fakes/fetcher.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/README.md
