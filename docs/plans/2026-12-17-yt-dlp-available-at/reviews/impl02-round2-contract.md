## Phase 02 implementation review: contract lens

**Verdict:** I found no Blocker or Major. Every promise in R9, R10, R11 and D7, D8, D9 has code that enforces it and a test that would fail without it. I checked the places each universal claim applies to and found one missed case, the deadline kill after streaming starts. It carries no third-party text, so I rated it a Nit. Everything below is a Nit.

### 1. Promises → enforcing code → test that fails without it

Code paths are under `/home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/`; tests are under `/home/geo/develop/mx-transcription/fetchers/yt-dlp/tests/`.

**R9 (only fetcher-composed text leaves a failed fetch)**
- **The rule:** enforced at `backend.py:162-165`, where the fallbacks are fixed phrase + type name, and the HTTP, certificate and guard branches are unchanged at `backend.py:129-137`. Every other `FetchError` detail is fixed or numeric: `backend.py:253,258,286,288,290,293-296,220,232,328,331,358,427`, `process.py:97`. This matches the list in notes.md#d7.
- **S1 (submitted secret):** `test_server.py:308`, backend only (accepted).
- **S2 (redirect secret):** `test_server.py:317` for the backend, and `test_server.py:338` for the response, the server WARNING line and stderr.
- **S3 (non-HTTP media error):** `test_server.py:326`.
- **S4 (403 unchanged):** `test_server.py:519`.
- **The job error message:** `src/mx_transcription/workers/fetch_client.py:113-124` copies only `code` and `detail`.
- **D7 "last yt-dlp exception":** enforced at `backend.py:118,124-125`; tested by `test_backend.py:393`. Removing the module filter would also break the `(RequestError)` assertion at `test_server.py:335`.
- **too_long prints the parsed duration:** `backend.py:293-296`; tested by `test_backend.py:406`.

**R10 / D8 (yt-dlp's messages only at DEBUG)**
- **Enforcing code:** `backend.py:94-105` and `backend.py:279`.
- **INFO is silent:** `test_server.py:338`.
- **DEBUG shows the message:** `test_server.py:367`.
- **DownloadError is still raised:** the code and type assertions in `test_server.py:338`.
- **Every place this applies:** `SingleMediaDL(opts)` (`backend.py:282`) is the only YoutubeDL in production. I checked the installed yt-dlp:
  - Its only logger calls are `.debug`, `.error` and `.warning` (`YoutubeDL.py:1015,1027,1151,1164,1180,4123`).
  - The request director goes through `_YDLLogger`, which calls `report_error`.
  - The JS runtimes are spawned with `stderr=PIPE` (`extractor/youtube/jsc/_builtin/deno.py:104-110`).
  - Nothing is missed.

**R11 / D9 (no traceback after streaming starts)**
- **Enforcing code:** `process.py:48-55`, plus `_request` (`backend.py:378-381`) and `_read` (`backend.py:384-390`).
- **Tests:** `test_server.py:386` (exit code 1, no traceback, no secret, the WARNING line) and `test_server.py:426`, which runs the real `-m` subprocess and checks that the parent's `RuntimeError` is still raised.
- **Every place this applies:** after the headers, every request and body read in `_media_chunks` goes through `_request` or `_read`, and `_stream` raises only `FetchError`. The places left are BrokenPipe (accepted) and the deadline kill (Nit 1 below).

**Task 2.3 (README):** covered at `fetchers/yt-dlp/README.md:25-37`.

### 2. Findings (all Nits)

1. **Deadline kill after streaming starts is never logged (R11, D9).**
   - The README (`README.md:29-31`: "logs every failure at WARNING … including one after streaming has started") and R11 both promise a WARNING line with code and detail for any failure after the headers.
   - The parent's timer (`process.py:86`) starts before the child computes its own deadline (`backend.py:262`). So the parent's SIGKILL always fires before `_stream`'s "wall-time cap exceeded" check (`backend.py:327-328`).
   - Result: a stream that runs out of time is logged only as the parent's fixed `RuntimeError`, with no `timeout` line.
   - This behaviour predates the phase and carries no third-party text. Either reword the README and R11, or accept it.
   - No test covers a deadline hit after streaming starts.

2. **`backend.py:293-296` (task 2.1): the duration can still round down to the limit.**
   - Input: duration 600.04 with a limit of 600 gives `duration 600s exceeds the limit` (checked).
   - That contradicts the name of the test `test_backend.py:419` ("never rounds down to the limit"), which only tries 600.4.
   - A float `inf` would print `duration infs`.
   - Cosmetic: yt-dlp already reduces `duration` to int or float (`YoutubeDL.py:2864-2873`).

3. **`test_server.py:546-548`: the new comment contradicts notes.md#d8.**
   - The comment says Python's last-resort handler "printed it at any level". notes.md#d8 (and your already-decided list) says urllib3's NullHandler stops that.
   - The added assertion at `test_server.py:561` passes on the base commit, so it guards against a future change, not against this diff. Fix the comment.

4. **`README.md:43` vs `test_server.py:326`.**
   - The table says "A redirect to another scheme is `unsupported_url`".
   - The new test shows a media request redirected to `ftp://` fails as `unavailable` (RequestError).
   - The README is only true for a page redirect during extraction. The wording predates the phase; the test now contradicts it.

5. **`backend.py:384-390` vs `backend.py:378-381` (D9, reuse).**
   - `_read` copies `_request`'s `except Exception → _classify(exc, url)` wrapper. If one copy changes (for example how `url` is passed), the two drift apart.
   - Catching every `Exception` also turns a programming bug in a read into `unavailable (<Type>)`. notes.md#d6 rejected that for `open` ("would hide bugs as `unavailable`").
   - The impact here is only on the log, since the core's view stays the same after streaming starts.

6. **R9 scenario 3 and the job-error part of S1/S2 are not tested end to end.**
   - Scenario 3 is checked only at `_request` (`test_server.py:326`); the job error message is not checked in this diff.
   - The risk is low: `fetch_client.py:117-124` only copies `detail`. Manual task 3.2 covers the job.

7. **Test setup is repeated (task 1.1, reuse).**
   - `create_app(lambda request: fetch_process(request, 10, True), api_key=KEY)` plus `TestClient(app).post(...)` appears three more times (`test_server.py:349,374,433`), alongside the older copies at `test_server.py:496,509,525,622`.
   - A second inline `subprocess.run([sys.executable, "-c", script])` harness (`test_server.py:409`) sits next to the one at `test_server.py:551`.
   - `client_for` (`test_server.py:42`) exists only for in-process backends. A subprocess-client helper would keep the `LOG_LEVEL` and environment handling in one place.

8. **Logger names are hard-coded (D8).**
   - `backend.py:100` (`"mx_fetcher_yt_dlp.yt_dlp"`) and `process.py:19` (`"mx_fetcher_yt_dlp.process"`) repeat the package name set at `process.py:30`.
   - If the package is renamed, they stop reaching the stderr handler. At INFO no text leaks, but DEBUG diagnosis is silently lost.

9. **Stale line references in `notes.md` (D9 section).**
   - "process.py:98-99" for the parent's `RuntimeError` is now `process.py:107-108`.
   - "chunk loop (process.py:46-47)" is now `process.py:48-50`.

### 3. Observability
The tests can observe each promise:
- stderr through `capfd`, since `fetch_process` inherits fd 2;
- the server WARNING lines through `caplog`;
- the `-m` logger naming through `test_server.py:426`.

The only gaps are Nits 1 and 6.

### 4. Reuse and placement
What the diff adds:
- **Code:** `_YtDlpLogger`, `_read`, the `process.logger`, and the try/except in `_run`.
- **Tests:** the `_open` helper, three secret constants, and the `/landing`, `/start`, `/short.wav` and `/other-scheme` handler branches.

The repository has no existing yt-dlp logger adapter or `_read` equivalent. The new logic sits next to similar code (`_classify`, `_request`, `_configure_logging`). The only duplications are Nits 5, 7 and 8.
