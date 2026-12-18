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
