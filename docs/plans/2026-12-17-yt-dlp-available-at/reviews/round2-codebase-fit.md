Design review round 2 (codebase fit): plan at /home/geo/develop/mx-transcription/docs/plans/2026-12-17-yt-dlp-available-at/

I found no Blockers and no Majors. There are 10 Nits below.

**Checked against the code and found true:**
- Guard texts at `fetchers/yt-dlp/src/mx_fetcher_yt_dlp/guard.py:52` and `:79`.
- yt-dlp 2026.12.12 in the fetcher venv:
  - `RequestDirector.send` puts errors from a handler that are not `RequestError` into `NoSupportingHandlers.unexpected_errors`, with no cause (`networking/common.py`, `networking/exceptions.py:30-50`).
  - `network_exceptions = (HTTPError, TransportError)` (`networking/exceptions.py:103`), and extractors catch only that tuple (`extractor/common.py:910`).
  - `_handle_extraction_exceptions` re-raises other exceptions when `ignoreerrors` is False (`YoutubeDL.py:1757-1761`). So notes.md#d6 holds for both paths.
  - The downloader sleeps `available_at - int(time.time())` (`downloader/common.py:465-466`), which matches notes.md#d1.
- Current code matches what the plan says commit 270a8a4 already does: `_wait_until_available`, `_http_detail`, the subprocess sends `detail` (process.py:414/465), the WARNING in `_error` (server.py:105), and `_DETAIL_MAX` plus `code: detail` in `fetch_client.py:28,117-124`.
- `refused_address` is not retried and `timeout` is retried (`fetch_client.py:33,37`). `FETCH_RETRY` allows 3 attempts (`workflows.py:63`).
- The job message is stored up to 2000 characters (`repositories.py:44,247`), so the 300-character cap does not conflict with it.
- The core refuses non-http(s) schemes and credentials when a URL is submitted (`api/transcriptions.py:346-349`).
- Only 270a8a4, of the 13 commits on this branch, has a `Co-Authored-By` trailer. That backs Assumptions › 6.

**Findings (all Nits):**

1. **Nit, Requirements › R8 vs Non-goals.** R8 says a guard refusal during "a media request" fails "never as another code or a crash". But a refusal on a later piece also goes through `_request` (backend.py:387). That happens after the headers are sent, inside the loop in `_run` (process.py:417-418), which has no handler for it. The subprocess crashes and the core retries it as a transport error. The Non-goals accept this for "a 403 on a later piece". Scope R8 to "before streaming" or "the first media request".

2. **Nit, Phase › Task 1.2 Verify.** The Verify wants "a backend INFO record on stderr" from running the process module. The backend's only INFO record is the wait (backend.py:325). A real subprocess fetching from a local origin goes through the generic extractor, which sets no `available_at`, so that record never appears. The Verify should say how to trigger it, for example `python -c` that patches the format and then calls `process._run()`.

3. **Nit, Task 1.2 / D3.** Task 1.2 configures logging from `LOG_LEVEL` in the subprocess, which makes yt-dlp's requests/urllib3 handler loggers active. At DEBUG, urllib3 logs the method, path and query of each request (`urllib3/connectionpool.py:550-556`). That puts the signed media URLs D3 rejects into the container log. The default stays INFO, because compose sets no `LOG_LEVEL` for `fetcher` (deploy/docker-compose.yml:238-240). The fix is to configure only the `mx_fetcher_yt_dlp` logger, or to hold urllib3 at WARNING.

4. **Nit, Task 2.2 Verify ("as tests/test_guard.py does").** That test restores `socket.socket.connect` but not `connect_ex` (fetchers/yt-dlp/tests/test_guard.py:84-93), so `connect_ex` stays guarded for the rest of the session. The new test should restore both, or use `monkeypatch`.

5. **Nit, Phase › Tasks preamble.** It says "270a8a4 already covers part of … 2.3–2.7". In fact nothing of 2.5 is there: `_error` still returns `str(exc)` for every code (server.py:103-106). The README also doesn't yet say refused addresses are never named (task 2.7).

6. **Nit, Task 2.7 / R5.** The README's `refused_address` row says "…or the scheme is not http(s)" (fetchers/yt-dlp/README.md:33), and backend.py:228 raises that code for a bad scheme or credentials. R5's fixed text, "leads to a refused address", misdescribes that case. Only the wording is affected, since the core refuses these URLs at submit. Task 2.7 should reconcile the README row with R5's text.

7. **Nit, Links › url-ingestion.** The link says "R8 restores its rule that refused addresses fail as `refused_address`". That plan's guard requirement says the job fails `media_unavailable` (docs/plans/2026-12-13-url-ingestion/plan.md:108-109). The `refused_address` rule comes from the fetcher README (README.md:33), so cite that instead.

8. **Nit, R4.** R4 says "Every failure the fetcher returns before streaming is logged". `_bad_request` (server.py:109-110) returns `{"code": "unsupported_url", …}` without going through `_error`, so it is never logged. Either limit R4 to fetch failures or send these through `_error`.

9. **Nit, Phase frontmatter.** `branch: null` and `base: null`, yet task 3.3's Verify uses `git log <base>..HEAD`, and Assumptions names `fix/7-available-at` and 270a8a4 as the start.

10. **Nit, Assumptions › 2 (deploy order).** It says "an old fetcher's detail always equals its code". That isn't true for the parent's `FetchError("timeout", "fetch deadline exceeded")` (process.py:460, unchanged from main) or for the `_bad_request` details. Deploying in either order is still safe, because neither text names an address. Only the wording is wrong.

One thing I couldn't check: task 3.1's baseline of 13 mypy errors on `main`. Measuring it would mean checking out `main` or writing a cache.
