# Notes · Wait for YouTube media to become available before fetching it

## Evidence

From issue #7, measured in `mx-transcription-fetcher-1` (yt-dlp 2026.12.12, deno 2.9.9) right after
extraction, with a fetcher-style request (`Range: bytes=0-65535`):

| Format | `available_at` vs now | Result |
| --- | --- | --- |
| 140-drc (the one `_select_format` picks) | +4.5 s | 403 |
| 251, 250, 249 | +4.5 s | 403 |
| 139 | −1.5 s | 206 |

After sleeping until `available_at` + 1 s, the same request for `140-drc` returned 206. Failed jobs:
`eef116d8b1154d4787a0a12394783fd6` (`youtu.be` form), `b742a6b7ac1244878d8870bb0b5f4aac`
(`watch?v=` form).

## D1 · How yt-dlp sets and honours `available_at`

- Rejected alternatives: yt-dlp's downloader (writes files); retrying a 403 (can't tell a late format
  from a refusal); picking an available format (lower quality, and all may be late).
- Set in `yt_dlp/extractor/youtube/_video.py` (`_get_available_at_timestamp`): `time.time()` plus
  the length of pre-roll ads in the player response, copied onto every format of that response.
- Honoured in `yt_dlp/downloader/common.py` before `real_download`: it sleeps
  `max(available_at) - int(time.time())` seconds. Truncating `now` makes the wait up to 1 s longer
  than exact, which is what the 1 s margin reproduces.
- The fetcher never calls yt-dlp's downloader (`simulate`, `skip_download`). It opens the media URL
  through `ydl.urlopen` so the address guard, byte cap and deadline apply to every byte (issue #5).
- Clocks: `available_at` is wall-clock, so the wait is `available_at + 1 - time.time()`. The
  deadline is on the monotonic clock (`time.monotonic() + FETCH_TIMEOUT_SEC`, set when `open`
  starts), so the check is `time.monotonic() + wait > deadline`, margin included.
- Logging: the fetch subprocess writes media to stdout, so its logging must go to stderr, which
  the server process inherits and the container log collects. Before this change the subprocess
  set up no logging, and Python's fallback handler drops records below WARNING.
  Only the `mx_fetcher_yt_dlp` logger gets the handler: at DEBUG, urllib3 logs each request's path
  and query, which for media requests carries signed parameters (round-2 review, N22).

## D6 · How a guard refusal reaches the backend

The guard raises `RefusedAddressError` (a plain `Exception`) with texts that name an address:
`host '<h>' resolves to refused address <ip>` (`guard.py:52`) and
`connection to refused address <ip> blocked` (`guard.py:79`).

yt-dlp 2026.12.12 hides it. `RequestDirector.send` (`yt_dlp/networking/common.py:118-130`) treats
any non-`RequestError` from a handler as unexpected: it logs it to stderr, keeps it in
`NoSupportingHandlers.unexpected_errors`, and raises `NoSupportingHandlers` with no `__cause__`.
Found by the round-1 codebase-fit review and checked in the source:

1. **Media request** (`_request` → `ydl.urlopen`): `_classify` doesn't find the guard error and
   falls back on the message, `unable to handle request: unsupported url scheme … + 2 unexpected
   error(s)`, which matches "unsupported url": the fetch fails as `unsupported_url`.
2. **Extraction** (a page redirecting to a refused address): extractors catch only `HTTPError`
   and `TransportError` (`extractor/common.py:910`), so `NoSupportingHandlers` escapes
   `extract_info` unwrapped. `open` classifies only `DownloadError` and re-raises it, the
   subprocess dies, the parent raises `RuntimeError`, the server answers 500 outside `_error`,
   and the core retries it as "fetcher returned 500".

No address leaks today, but R8 is broken. D6 fixes both: `_classify` adds `unexpected_errors` to
the errors it walks, and `open` classifies `yt_dlp.networking.exceptions.RequestError` (the base of
`NoSupportingHandlers`, `HTTPError` and `TransportError`) as well as `DownloadError`. Once the
guard's text is the detail, it crosses the subprocess (R4), so R5's fixed text at `_error` is what
keeps it out of the response.


Rejected alternatives: matching the guard's text in messages (yt-dlp never puts it there); catching
every exception in `open` (would hide bugs as `unavailable`).

## D7 · Where third-party text entered the detail (PR #8 finding P1)

Checked against yt-dlp 2026.12.12 and reproduced with a local server on 2026-12-17:

- `UnsupportedError(url)` builds `Unsupported URL: {url}` (`yt_dlp/utils/_utils.py:1023-1027`).
- The generic extractor follows a redirect by returning `url_result(full_response.url)`
  (`extractor/generic.py:844-849`); on the target page, with no media found, it raises
  `UnsupportedError(url)` with the redirect target (`generic.py:980`).
- `_handle_extraction_exceptions` passes `str(e)` to `report_error` (`YoutubeDL.py:1755-1756`);
  `trouble` prints it to stderr and raises `DownloadError(message, exc_info)` (`YoutubeDL.py:1093,1110`).
- `_classify`'s fallback returned `FetchError("unsupported_url", msg[:300])`. Since phase 01 the
  subprocess sends that detail on, so it reached the job.

Reproduction: `/start` redirecting to `/landing?token=REDIRECT-SECRET-123`, a page without media,
gave the detail `error: unsupported url: http://127.0.0.1:…/landing?token=redirect-secret-123`, and
yt-dlp printed `ERROR: Unsupported URL: …?token=REDIRECT-SECRET-123` to stderr. The stderr line
predates PR #8; the job exposure is new in it.

Every other `FetchError` detail is already fetcher-composed: fixed phrases (`playlists are refused`,
`temporary origin failure`, …), D3's status and host, the guard's own text (R5 keeps it in the
log), and `duration {duration}s`, which formats a site-supplied value and is changed to print the
parsed number.


Every detail the fetcher writes after phase 02 (backend.py, process.py):

- HTTP failures: `HTTP <status> from <host>` (D3); `certificate verification failed`;
  `temporary origin failure`.
- Fallbacks: a fixed phrase per code plus an exception type name (D7).
- Fixed phrases: `no downloadable media with audio`, `playlists are refused`, `site returned
  nothing`, `live media is refused`, `wall-time cap exceeded`, `media exceeds the byte limit`,
  `the media host returned an empty range`, `fetch deadline exceeded`, `expected an HTTP(S) URL
  without credentials`, `invalid or refused host`.
- Numbers: `duration <seconds>s exceeds the limit` (parsed), `media becomes available in <n>s, past
  the deadline` (R2).
- The guard's refusal, which names the address; `_error` replaces it with R5's text.

## D8 · yt-dlp's output channels

`to_stderr` sends to `params['logger'].error` when a logger is set (`YoutubeDL.py:1026-1027`);
`to_screen` and `write_debug` also prefer the logger. The request director logs through the same
`YoutubeDL` (`networking/common.py:118-130`), so its `Unexpected error: RefusedAddressError: …` line
is caught too. `trouble` raises `DownloadError` after printing, logger or not.

Discarding these messages was rejected in design review round 3: they are the only record of why a
non-HTTP failure happened. YouTube's private, sign-in, bot-check and "Video unavailable" refusals
all reach `report_error` as a plain `ExtractorError`, so the type name alone can't tell them apart.
Writing them at DEBUG to a child of `mx_fetcher_yt_dlp` reuses the subprocess's handler (D1): off at
the default INFO, on when an operator sets `LOG_LEVEL=DEBUG`.

A few writes bypass the logger (impl review J7): `parse_codecs` prints `WARNING: Unknown codec
<codec>` (utils/_utils.py:3089), handler-import and deprecation `warnings.warn` calls print fixed
text, and `to_stdout` is reached only with `verbose` or `debug_printtraffic`, both off. None holds a
URL. urllib3's own WARNINGs never reach stderr: urllib3 gives its logger a `NullHandler`, so
Python's last-resort handler doesn't fire (checked during impl review, J3).

## D9 · Tracebacks after streaming starts

`_run` wraps only `backend.open`; the chunk loop (process.py:48-50 after the fix) has no handler, so a failure
there prints a chained traceback at any log level. On a later piece, `_request` raises
`_classify(exc) from exc`, so the yt-dlp exception prints too. Reproduced during apply: a later
piece redirected to `ftp://…?sig=…` prints the signed URL three times, in requests'
`InvalidSchema`, yt-dlp's `RequestError` and (before D7) the `FetchError`. The review's first
example, a refused connection, holds no URL with yt-dlp's requests handler: its text is
`HTTPConnection(host=…, port=…): Failed to establish a new connection`. The parent turns any nonzero exit after the headers into
`RuntimeError("fetch subprocess stopped before completing the stream")` (process.py:107-108 after the fix), so
exiting with status 1 keeps the core's view. Found in design review round 4; predates PR #8.
Impl review round 1 added body reads: yt-dlp's response adapter raises `TransportError`,
`IncompleteRead` or `SSLError` from `read` (networking/_requests.py:132-157), so `_read` classifies
them as `_request` does. Under `python -m`, `__name__` is `__main__`, so the subprocess's logger is
named explicitly to reach the package handler.

Impl review round 2: the parent starts its timer at spawn (process.py:86), the subprocess only after
startup (backend.py:262), so the parent's SIGKILL always lands first and the subprocess's own
`wall-time cap exceeded` check practically never fires. The parent therefore logs
`fetch failed after streaming started: timeout (fetch deadline exceeded)` when it killed the stream.
