# mx-fetcher-yt-dlp

The only yt-dlp consumer in mx-transcription. It turns one URL into one streamed media
file and knows nothing about Temporal, PostgreSQL, job records, MCP or mx-knowledge.
mx-transcription's core bans yt-dlp (`tests/test_dependency_isolation.py`); this project
exists so the ban stays true.

## Contract

Bearer auth with `FETCH_API_KEY` on `POST /v1/fetch`; `GET /health` is unauthenticated
for container health checks. Downloads are disabled when the key is empty.

Request: `{"url": str, "max_bytes": int, "max_duration_seconds": float}`.

Success: `200` streaming body — the best audio-only format, or a combined format only
when there is none — with response headers. The fetcher supports direct HTTP(S) media representations and
refuses sources available only as segmented HLS or DASH streams.

| Header | Meaning |
| --- | --- |
| `x-filename` | File name, extension normalized to mx-transcription's media allowlist |
| `x-content-type` | Media type of the returned container |
| `x-duration-seconds` | Duration, omitted when the site does not report one |

Failure: JSON `{"code": ..., "detail": ...}` with one of the stable codes and its HTTP
status. `detail` is free text for people, written by the fetcher itself, such as
`HTTP 403 from <host>` or `the site or its media is not supported (UnsupportedError)`. It never
carries yt-dlp's or the site's message text, so it never holds a URL; an HTTP failure names only
the responding host. The fetcher logs every fetch failure at WARNING with its full detail
(request-validation replies are not fetch failures), including one after streaming has started,
which ends the stream short. A `refused_address` response always carries the fixed detail `the URL leads to an address
or scheme the fetcher refuses` and never names the refused address, which appears only in the
fetcher's log.

yt-dlp's own messages, such as why a site refused a video, are logged only at
`LOG_LEVEL=DEBUG`. They can hold full URLs, signed media URLs included, so use DEBUG for
diagnosis only.

| Code | HTTP | Meaning |
| --- | --- | --- |
| `unsupported_url` | 415 | Playlist, or a site/formats yt-dlp cannot serve |
| `unavailable` | 404 | Removed, private, geo-blocked or login-required media |
| `refused_address` | 403 | The URL leads to an address or scheme the fetcher refuses: any address involved (page, redirect or media host) is private/loopback/link-local/CGNAT/multicast/reserved, or the submitted URL's scheme is not http(s). A page that redirects to another scheme is `unsupported_url`; a media request redirected there is `unavailable` |
| `too_large` | 413 | Media exceeds `max_bytes` |
| `too_long` | 413 | Reported duration exceeds `max_duration_seconds` |
| `live_stream` | 415 | Live media, refused by design |
| `timeout` | 504 | Temporary origin failure or `FETCH_TIMEOUT_SEC` exceeded before streaming |

## Network guard

Each fetch runs in a separate process group with a wall-time limit. The Python socket
guard checks the numeric address at connect time, including after DNS changes and redirects.
The server terminates the fetch process group at the deadline or when the client disconnects. yt-dlp is configured with no cookies, no
config files, no cache, no playlist processing and **no external downloader**, so
FFmpeg never fetches anything itself. A yt-dlp JS-execution subprocess (Deno) can open
its own socket outside this in-process guard, so the guard is layered with the container's
network isolation: the fetcher is egress-only and its only internal peer is the cpu worker,
so no path — guarded or not — reaches a postgres, Temporal, API, or engine.
`FETCHER_ALLOW_PRIVATE=true` disables the guard for tests only; never set it in a deployment.

## Run

```bash
uv run mx-fetcher-yt-dlp --port 8192   # reads FETCH_API_KEY, FETCH_TIMEOUT_SEC from env
cd fetchers/yt-dlp && uv run pytest    # no network access needed
```
