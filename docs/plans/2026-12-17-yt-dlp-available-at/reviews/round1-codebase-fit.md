Design review: docs/plans/2026-12-17-yt-dlp-available-at. I reviewed plan.md, phases/01-wait-and-keep-the-cause.md and notes.md against the working tree, which is commit 270a8a4 on fix/7-available-at. There are no ADRs or guidance files, so I judged against the conventions the code already follows.

Most of the plan's claims hold. The 1 s margin and the `max(available_at) - int(time.time())` wait match `.venv/.../yt_dlp/downloader/common.py:465-466`. `_get_available_at_timestamp` is at `extractor/youtube/_video.py:3980`. The guard texts sit at `guard.py:52` and `guard.py:79` as the notes say. The fetch retry limit is `FETCH_RETRY maximum_attempts=3` (workflows.py:63). The rollout claim (a new core with an old fetcher shows the code alone) is correct, because the old subprocess sent `FetchError(code)` with `str == code`. No commit on main has a `Co-Authored-By` trailer. Tasks 1.1 to 3.3 add up to 11. I found two Majors and three Nits.

## Major 1: notes.md › D4, Decisions › D4, R5 and tasks 2.2/2.5 misdescribe how a guard refusal reaches the code

The notes say: "During a media request, `_request` raises `FetchError("refused_address", str(exc))`: the text holds the IP" and "During extraction, yt-dlp wraps the error in `DownloadError`; `_classify` walks the chain…". Neither happens with the pinned yt-dlp 2026.12.12.

- **Why the error is swallowed.** `RefusedAddressError` is a plain `Exception`, not an `OSError`. Neither the requests handler nor the urllib handler catches it: urllib re-raises it as "unexpected" at `_urllib.py:471-473`. `RequestDirector.send` (`networking/common.py:118-130`) then logs it and raises `NoSupportingHandlers("Unable to handle request: … + 2 unexpected error(s)")`. The `RefusedAddressError` ends up only in `.unexpected_errors`, with no `__cause__` or `cause`, and `_classify` (backend.py:121-127) never walks that attribute.
- **Media-request path, checked by a run.** I ran a quick in-memory script with `python -B` that wrote no files. With the guard installed, `_request(ydl, "http://127.0.0.1:9/x", …)` gave:
  - code `unsupported_url`
  - detail `unable to handle request: unsupported url scheme: "http" (websockets) + 2 unexpected error(s)`

  The fallback at backend.py:138 matches "unsupported url". `_request`'s `isinstance(exc, RefusedAddressError)` branch (backend.py:347) is never reached.
- **Extraction path, checked by a run.** With `check_host` stubbed to stand in for a public host that redirects, `YtDlpBackend.open` raised a bare `NoSupportingHandlers`, not a `FetchError`. `extractor/common.py:910` catches only `network_exceptions = (HTTPError, TransportError)`, so the error is never a `DownloadError`, and `open` re-raises it at backend.py:285. The child process then crashes, the parent raises `RuntimeError` (process.py:75), and the server answers 500 without going through `_error`. The core treats that 500 as retryable "fetcher returned 500" (fetch_client.py:118-119), so a refused redirect is retried as a transient failure.

What this means for the plan:
- No IP leaks today, which is good. The address appears only in yt-dlp's "ERROR: [requests] Unexpected error: RefusedAddressError: connection to refused address 127.0.0.1 blocked" line on the child's stderr.
- R5 scenario 2 ("the failure is still `refused_address`") is false for real refusals.
- The fallback in task 2.2 matches text that never appears in the message, and its verify uses a made-up `DownloadError`.
- The verify for task 2.5 uses a fake backend, so no task tests R5 scenario 1 ("a URL that redirects to a private address").
- D4's "Every failure, in-process or from the subprocess, leaves through `_error`" is also wrong for this crash path.

Suggested fix:
- Have `_classify` walk `NoSupportingHandlers.unexpected_errors`.
- Have `open` classify non-`DownloadError` yt-dlp `RequestError`s too.
- Add a real guarded test: a local origin, `check_host` stubbed, guard installed, a request through `ydl.urlopen` and `extract_info`. It should assert `refused_address`, a fixed detail, and the address present only in the log.
- Alternatively, state under Open questions that this is out of scope.

## Major 2: the "waiting…" log never appears (task 1.1 and task 3.2 › Verify)

Task 3.2's verify needs "the fetcher log shows the wait", and 1.1 says "log the wait". `_wait_until_available` logs at INFO (backend.py:325), but it runs in the fetch subprocess (`python -m mx_fetcher_yt_dlp.process`). Nothing configures logging there: `logging.basicConfig` is called only in `server.main` (server.py:168), and process.py has no logging setup. Python's last-resort handler prints only WARNING and above, so the INFO line is dropped and 3.2's verify will fail in the container. Fix it by configuring logging in `process._run`, for example from `LOG_LEVEL`, which the child already inherits through the environment (process.py:45). Or log at WARNING, or send the wait back to the parent.

## Nits

- **R4 and D4 (scope):** "A fetch failure's detail is logged… and appears in the job error message" is stated for every failure. A failure after streaming has started, such as a 403 or an expiry on a later range piece (backend.py:387), is re-raised past `_error` (server.py:69-71) and reaches the job as `fetch failed (<httpx error>)`. Either limit R4 to failures before the stream starts or say this case is accepted.
- **Phase › 3.1 Verify:** It runs `uv run mypy src` but then judges "the fetcher's test mypy errors are no more than the 13 on `main`". `mypy src` does not type-check tests, so the verify cannot measure what it claims. Name the command that produces the 13.
- **Plan › Why:** "`_classify` turned every 4xx into a bare `unavailable`" is not quite right: 408 and 429 became `timeout` (backend.py:111 on main). It matters because R3 scenario 2 relies on that existing mapping.

Relevant files:
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/backend.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/process.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/server.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/guard.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/.venv/lib/python3.12/site-packages/yt_dlp/networking/common.py
- /home/geo/develop/mx-transcription/fetchers/yt-dlp/.venv/lib/python3.12/site-packages/yt_dlp/networking/_urllib.py
- /home/geo/develop/mx-transcription/src/mx_transcription/workers/fetch_client.py
