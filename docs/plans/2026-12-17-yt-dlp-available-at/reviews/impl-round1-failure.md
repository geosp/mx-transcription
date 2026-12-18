Implementation review of phase 01 (failure lens). Diff reviewed: f189bae..HEAD, which is the single commit 2e8b050.

**Verdict:** no Blockers and no Majors. The new wait step is safe when it is killed, cancelled, retried or run alongside another fetch. Seven Nits follow. I ran nothing (read-only review), so the test pass and the manual check in task 3.2 are taken as reported.

## Long-running units, in order

**Fetch subprocess** (`/home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/process.py:34-47`):
1. `_configure_logging()`
2. `json.load(stdin)`
3. `install_guard`
4. `YtDlpBackend.open` (`backend.py:223-294`):
   - `urlsplit` and `check_host` (a DNS lookup)
   - `deadline = monotonic() + timeout_sec` (:242)
   - `SingleMediaDL(opts)`
   - `extract_info` (network)
   - playlist, live and duration checks, then `_select_format`
   - `_wait_until_available` (:284, new): logs at INFO, then `time.sleep`
   - `_request` for the first range (:285)
   - on any exception: `ydl.close()`, then classify if it is a `DownloadError`, `RequestError` or `RefusedAddressError`, else re-raise (:286-292)
5. Print one JSON line: either the error `{code, detail}` or the head.
6. Stream chunks to stdout.

**Parent, `fetch_process`** (`process.py:50-109`):
- spawn the subprocess (stderr inherited, not piped, so logging can't deadlock)
- `call_later(timeout_sec, expire)` (:78)
- write stdin, drain, `readline`
- if `expired`, raise `timeout`; if EOF, `RuntimeError`; if the line has `code`, `FetchError(code, detail)` (:88-94)
- `finally` (:103-109): cancel the timer, SIGKILL the process group, drain, wait

**Server** (`server.py:63-94`): `send_stream` races against `watch_disconnect`. A disconnect cancels `send_stream`, which runs `fetch_process`'s `finally` and so kills the subprocess. A `FetchError` before streaming goes to `_error` (:107-111): log at WARNING, swap in the fixed text for `refused_address`, build the JSON response.

**Core activity, `fetch_media`** (`cpu_activities.py:152-240`): only the message text changed (`fetch_client.py:112-124`). Retries come from `FETCH_RETRY` (3 attempts, `workflows.py:63`). The job message is truncated at 2000 characters (`repositories.py:44,247`), so a message of about 345 characters fits.

## Failure cases checked
- **Failure before any state is saved:** none of the new steps keep state. A `FetchError` from the wait is caught at `backend.py:286`, `ydl` is closed, the error is re-raised unchanged, and it leaves through `_error`.
- **Death during the sleep:** the parent's deadline kill makes `readline` return EOF. `expired` is checked before EOF (`process.py:88`), so the result is `timeout`, which the core retries with a fresh extraction and so a fresh `available_at` (D2 holds).
- **Cancellation while waiting:** the core cancels and httpx closes. The server's `watch_disconnect` fires, `send_stream` is cancelled, and `fetch_process`'s `finally` sends SIGKILL (`server.py:81-94`, `process.py:103-109`). The sleeping subprocess does not outlive the job.
- **Partial write:** the error line is one `print` with `flush`. Details are short (guard text, `HTTP n from host`, and yt-dlp messages capped at 300 characters by `_classify`), and `json.dumps` escapes newlines, so the line stays one atomic pipe write.
- **Overlapping runs:** each fetch runs in its own subprocess with nothing shared. A zombie attempt and its retry in the core stay fenced per attempt, as before.
- **State a previous run left:** the test fixtures restore `connect` and `connect_ex` through monkeypatch (`test_server.py:188-204`). `_LateYdl.available_in` is first set through monkeypatch, so later direct changes to it are undone at teardown.
- **Hidden guard errors (D6):** yt-dlp keeps handler exceptions that aren't `RequestError` only in `unexpected_errors` (`yt_dlp/networking/common.py:116-129`), and `NoSupportingHandlers`' message never contains their text (`yt_dlp/networking/exceptions.py:30-48`). `_classify` treats `pending` as a stack and pushes `unexpected_errors` last, so the guard error is examined first. `NoSupportingHandlers` is not a `TransportError` subclass, so it doesn't set `transient` first. Errors logged with `is_error=False` don't raise (`YoutubeDL.py:1106`).
- **`LOG_LEVEL`:** a value the subprocess can't parse also makes the server's `logging.basicConfig` fail at startup (`server.py:173`). The subprocess can't crash on a value the server accepts, and the fetcher container doesn't set it anyway (`deploy/docker-compose.yml:234-240`).

## Nits
- N1 · `backend.py:242,329` vs `process.py:78` · R2, D2: the subprocess measures its deadline from after interpreter start, the yt-dlp import and `check_host`'s DNS lookup, while the parent's kill timer starts at spawn. A wait that ends inside that gap of a few seconds passes the R2 check, sleeps, and is killed as `timeout` with "fetch deadline exceeded" instead of R2's detail. The check also leaves no time for the media request after the wait, which is the "vaguer message" outcome D2 rejects. The code is still `timeout`, so this only bites when extraction has used almost all 1800 s. Exposing test: `fetch_process(..., timeout_sec=3)` against a format with `available_at` 2.5 s ahead; expect R2's detail, get "fetch deadline exceeded".
- N2 · `backend.py:324-332` · R4, D4: an `available_at` of NaN passes both checks, `time.sleep(nan)` raises `ValueError`, the subprocess crashes, and the server answers 500 outside `_error`. The core then retries it as "fetcher returned 500". yt-dlp is unlikely to produce NaN, but `math.isfinite` would close it. Other crashes not in the `except` tuple (`KeyError`, bad JSON in the parent) also still bypass `_error`'s WARNING line; uvicorn logs them at ERROR. So D4's "every fetch failure leaves through `_error`" holds only for `FetchError`.
- N3 · `test_backend.py:19,183` · R3, D3: the page (`upload.example.org/clip`) and the media (`upload.example.org/clip/a.webm`) share a host, and the subprocess test uses 127.0.0.1 for both. No test can tell a page-host detail from a media-host detail, which is D3's whole reason to name the host. The `url` fallback in `_http_detail` (`backend.py:82`) is never reached either, because every test `HTTPError` carries `response.url`.
- N4 · `test_server.py:221-228` · R8, task 2.2: the refused-media-host test calls `_request` directly rather than `open` with a format on 127.0.0.2. That leaves `open`'s new `except` tuple, and the wait before the request, unexercised on this path.
- N5 · `server.py:109` · R4: the log line uses the mapped `code`, so an unknown code from the subprocess is logged as `unavailable` and the original code is lost from the log.
- N6 · `fetchers/yt-dlp/README.md:26` and `backend.py:145` · D3 (can't fully verify): the README says `detail` "never holds a media URL", but `_classify`'s fallback passes up to 300 characters of yt-dlp's free text, which now reaches jobs. The plan's Assumption covers it ("yt-dlp's other text that reaches a job is about the page the client submitted"). I found no counterexample: transport errors become the fixed text "temporary origin failure".
- N7 · phase task 3.2 · R1: it is ticked, but the repository holds no evidence that the issue #7 link was transcribed or that the wait line appeared in the fetcher log. This is unverifiable from the diff.

The commit has no `Co-Authored-By` line (task 3.3) and includes the `docs/main-instructions.md` deletion you asked for.

Files: `/home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/backend.py`, `/home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/process.py`, `/home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/server.py`, `/home/geo/develop/mx-transcription/fetchers/yt-dlp/tests/test_backend.py`, `/home/geo/develop/mx-transcription/fetchers/yt-dlp/tests/test_server.py`, `/home/geo/develop/mx-transcription/src/mx_transcription/workers/fetch_client.py`, `/home/geo/develop/mx-transcription/fetchers/yt-dlp/README.md`
