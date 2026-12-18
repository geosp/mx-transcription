## Phase 02 review: R9, R10, R11 against the contract

I found one Major problem and nine Nits. Most promises have code that enforces them and a test that would fail without it. The Major is that R11 covers only part of its own scope.

### How each promise is enforced and tested

**R9: only text the fetcher wrote leaves a failed fetch**
- **Fallback details** use a fixed phrase plus a type name.
  - Code: `/home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/backend.py:118,124-125,162-165`.
  - Tests: `/home/geo/develop/mx-transcription/fetchers/yt-dlp/tests/test_backend.py:393-403` and `/home/geo/develop/mx-transcription/fetchers/yt-dlp/tests/test_server.py:300-327`. Both would fail on the base, which used `msg[:300]`.
- **The yt-dlp-only filter in D7** is enforced. `test_server.py:318-327` expects `(RequestError)`; without the filter the name would be requests' `InvalidSchema`.
- **`too_long` prints the parsed duration**: `backend.py:293`, tested at `test_backend.py:406-416`.
- **Response and WARNING line, through the subprocess**: `test_server.py:330-352`.
- **Scenario 4 (HTTP 403)** is unchanged and still covered by `test_backend.py:364,377` and `test_server.py:485-500`.
- **Job error message**: the core is unchanged (`/home/geo/develop/mx-transcription/src/mx_transcription/workers/fetch_client.py:117-123`). It is covered only because the detail tests check the exact string.
- **Universal check**: I went through every `FetchError(` in `src/` (backend.py:129-415, process.py:97,102). Every detail is written by the fetcher. The one exception is the guard's text, which D7 allows and `_error` replaces.

**R10 and D8: yt-dlp's messages only at DEBUG**
- Code: `backend.py:94-105,279`; the level is set in `/home/geo/develop/mx-transcription/fetchers/yt-dlp/src/mx_fetcher_yt_dlp/process.py:30-33`.
- At INFO, `test_server.py:344,352` fails without the logger. At DEBUG, `test_server.py:355-371` checks yt-dlp's message is shown.
- `SingleMediaDL` (backend.py:282) is the only yt-dlp instance in `src/`. yt-dlp's `_YDLLogger` and its urllib3 forwarding both pass through `params['logger']`.

**R11 and D9: a failure after streaming starts**
- Code: `process.py:48-55`. Test: `test_server.py:374-411`, which checks exit code 1, no "Traceback", no secret, and the WARNING line.

**Reuse**
- `_YtDlpLogger` has no equivalent anywhere in `src/` or `fetchers/yt-dlp/src`.
- `/home/geo/develop/mx-transcription/src/mx_transcription/workers/cpu_activities.py:222` builds `fetch failed (<TypeName>)` the same way, but independently. No finding.
- `test_too_long_prints_the_parsed_duration` correctly reuses the existing `_MediaYdl` fake.

### Findings

**1. Major (R11, D9, README): a read error while streaming still prints a traceback and logs no code**
- **Where**: `backend.py:401`, `process.py:51`.
- **Failure scenario**:
  - A fetch has sent its headers, and the media host resets the connection or cuts a piece short partway through. This is a normal network failure, not a bug.
  - `response.read(_CHUNK)` at backend.py:401 is not wrapped. Unlike `_request`, nothing passes its error to `_classify`.
  - yt-dlp's response adapter raises `TransportError`, `IncompleteRead` or `SSLError` (`.venv/.../yt_dlp/networking/_requests.py:139-157`). None of these is a `FetchError`.
  - The error passes through `_media_chunks` and `_stream`, which only has a `finally`. It also passes `_run`, whose `except FetchError` is at process.py:51.
  - Result: Python prints a chained traceback, and no WARNING line with a code and detail is logged.
- **Contract**:
  - R11 says "A fetch that fails after its headers were sent logs its code and detail at WARNING, prints no traceback".
  - The Risks section says "expected failures are caught (R8, R11)".
  - The README now says failures are logged at WARNING "including one after streaming has started".
  - D9 narrows the fix to `FetchError`, but a dropped connection is exactly the expected failure the plan means.
- **Leak risk**: low. urllib3 messages name the host, not the query.
- **Test that would expose it**: a media server route that sends a `Content-Length` larger than its body and then closes, fetched through the R11-style subprocess script or `fetch_process`. Assert that stderr has no "Traceback" and has a `fetch failed after streaming started:` line.
- **Fix**: wrap the read loop in `_media_chunks` with `except Exception as exc: raise _classify(exc, url) from exc`, the same pattern `_request` uses at backend.py:377-378.

**Nits**
- **N1 · R10, D8 · yt-dlp writes some text past the logger.** `yt_dlp/utils/_utils.py:3089` (`parse_codecs`) writes `WARNING: Unknown codec {full_codec}` straight to stderr, and the codec string comes from the site. `YoutubeDL.to_stdout` (YoutubeDL.py:1002-1010) also ignores the logger, though nothing calls it with the current options. So the `_YtDlpLogger` docstring ("yt-dlp prints nothing itself") and D8's "every message it would print" overclaim. No URL is involved, so the impact is low.
- **N2 · R11, Summary · the server process still logs a traceback.** Every failure after streaming starts makes `chunks()` raise `RuntimeError` (process.py:108), which uvicorn logs as "Exception in ASGI application". The text is fixed and holds no URL, and D9 keeps the parent's handling unchanged on purpose. But the container log still shows a traceback, which goes against the Summary's "without a traceback".
- **N3 · R11, Task 2.4 · the end-to-end "stream ends as a failure" is untested.**
  - Task 2.4 says "the parent still ends the stream with its RuntimeError", but the R11 test only checks `returncode == 1`.
  - No test sends a non-zero exit after the headers through `fetch_process` (process.py:107-108). A search for "stopped before" in the tests finds nothing.
  - The test also swaps in a fake backend that uses a yt-dlp instance without the new logger and skips `_stream` and `_media_chunks`.
- **N4 · R10 · the INFO test doesn't pin the log level.** `test_server.py:330-352` inherits `os.environ`, so it only tests INFO when `LOG_LEVEL` is unset. A developer with `LOG_LEVEL=DEBUG` exported gets a spurious failure. Fix: `monkeypatch.setenv("LOG_LEVEL", "INFO")`.
- **N5 · D4, R4 · there are now two failure-log formats.** `process.py:54` writes `fetch failed after streaming started: %s (%s)`, separate from `server.py:109` `fetch failed: %s (%s)`. D4 calls `_error` the single exit, and if the two drift, a search or alert on `fetch failed: ` misses failures after streaming starts. A shared helper or a shared prefix would avoid that.
- **N6 · Task 1.1 · the new `_open` test helper isn't reused.** `test_server.py:289-294` adds it, but the near-identical inline `pytest.raises` + `YtDlpBackend(...).open(...)` blocks at `test_server.py:243-268` and `414-419` don't use it.
- **N7 · R9 · the README overclaims.** It says `detail` "never carries text from yt-dlp or the site". But in `HTTP 403 from <host>` the host is the site's (redirect) target, which D3 accepts, and the README's own example shows it.
- **N8 · R9 · rounding can contradict the limit.** `backend.py:293` uses `:.0f`, so a 600.4 s duration with a 600 s limit reads "duration 600s exceeds the limit". It's cosmetic and still text the fetcher wrote.
- **N9 · R9, Risks · a non-numeric duration would crash with site text.** `backend.py:292` `float(duration)` raising `ValueError` would crash the subprocess, and the traceback would carry the site's value. This predates the phase, the Risks section accepts it, and yt-dlp normally normalises duration to a number first.
- **N10 · docs · the plan's phase table is stale.** `/home/geo/develop/mx-transcription/docs/plans/2026-12-17-yt-dlp-available-at/plan.md` still shows `| 02 | ... | in-progress | 0/8 |`, while the phase file has 7 of 8 tasks checked.
