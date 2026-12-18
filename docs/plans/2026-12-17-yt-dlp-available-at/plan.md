---
title: Wait for YouTube media to become available before fetching it
status: implemented
created: 2026-12-17
updated: 2026-12-17
risk: rigorous
triggers: [security]
design_review: { status: passed, rounds: 2, last: 2026-12-17 }
approved: 2026-12-17
adr_review: null
---

# Wait for YouTube media to become available before fetching it

## Summary

YouTube links fail as `media_unavailable` (issue #7): their media URLs answer 403 until the
format's **available_at**, a few seconds after extraction, and the fetcher requests the media at
once. The fetcher will sleep until `available_at` plus 1 s, as yt-dlp's own downloader does, and
fail as `timeout` if the wait would pass the fetch deadline.

The real cause (a 403 from the media host) reached no log or job. The fetcher will record
`HTTP <status> from <host>` as the failure's detail, log it, and send it to the core, which adds
up to 300 characters of it to the job's error message. Any address-guard refusal will fail as
`refused_address` instead of crashing the fetch, and the address never leaves the fetcher.

```text
extract ──▶ select format ──▶ wait until available_at (R1, R2) ──▶ ranged media requests
failure: backend detail ──▶ subprocess ──▶ fetcher log + JSON detail ──▶ core job error (R3–R8)
```

Main risk: API clients see more fetcher text. Mitigation: host only, never a URL (D3); a fixed
text for refused addresses (R5); a length cap (R6). Most of this is in unpushed commit `270a8a4`;
this plan checks it and adds R5, R8 and the subprocess logging (D1).

## Why

- `https://www.youtube.com/watch?v=9VuKHN-Kkvg` failed twice on 2026-12-17 at 20:43 EST
  (2026-12-18 01:43 UTC), while `yt-dlp` in the same container downloaded it at once. The
  selected format had `available_at` 4.5 s ahead and answered 403 until then, 206 after it.
  Details: notes.md#evidence
- The cause was lost on the way. `_classify` turned a 403 into a bare `unavailable` (408 and 429
  became `timeout`, other 4xx `unavailable`). The fetcher's error JSON always had a `detail` field,
  but the fetch subprocess sent its parent only the code, and the core ignored `detail` anyway.
  Finding the 403 took a reproduction inside the container.
- A redirect to a private address does not fail as `refused_address`: yt-dlp hides the guard's
  error, so the fetch either fails as `unsupported_url` or crashes, and the core retries the crash
  as transient. Details: notes.md#d6

## What changes

- The fetcher waits for a format's `available_at` before its first media request.
- An HTTP failure's detail names its status and host; the detail crosses the subprocess, is logged
  at WARNING, and is returned in the error JSON.
- Guard refusals during extraction or a media request fail as `refused_address`; the response
  carries a fixed detail and the address stays in the fetcher's log.
- The core's job error message carries the fetcher's detail, capped.
- `fetchers/yt-dlp/README.md` documents `detail`.

### Non-goals

- No new error codes, HTTP statuses or retry rules, in the fetcher or the core.
- No change to format selection.
- Failures after the media starts streaming (e.g. a 403 on a later piece) still reach the job as a
  transport error; they need a channel after the response headers and are left for later.

## Terms

- **available_at**: a Unix time (seconds) that yt-dlp attaches to a format; the media URL answers
  403 before it. YouTube derives it from pre-roll ad length.
- **fetcher**: the isolated yt-dlp service (`fetchers/yt-dlp/`) that turns one URL into one capped
  media stream; each fetch runs in its own subprocess.
- **core**: the main application (API and cpu worker) that calls the fetcher and records jobs.
- **address guard**: the fetcher's check, at every socket connect, that refuses private, loopback
  and other non-public addresses; its error names the address.
- **fetcher code**: the fetcher's stable failure codes (`unavailable`, `refused_address`,
  `timeout`, …); the core maps them to job codes such as `media_unavailable`.
- **media host**: the host serving the media bytes (e.g. `*.googlevideo.com`), often not the page's host.
- **detail**: the free-text cause carried next to a fetcher code, in `FetchError` and in the error
  JSON `{"code", "detail"}`.
- **exception chain**: the `__cause__`/`__context__` links `_classify` follows to find the original
  error inside yt-dlp's wrappers.
- **fetcher modules**: `backend` wraps yt-dlp (`YtDlpBackend.open` extracts and streams;
  `_request` makes each media request; `_classify` maps errors to fetcher codes); `process` runs one
  fetch in a subprocess; `server` is the HTTP API, whose `_error` builds every error response.
- **FetchClient / fetch_media**: the core's HTTP client for the fetcher, and the cpu worker's
  Temporal activity that uses it.
- **core retry**: `fetch_media` makes up to 3 attempts; `timeout`, a fetcher 5xx without a code and
  a transport error are retried, every other fetcher code fails the job at once.
- **fetch deadline**: `FETCH_TIMEOUT_SEC` (default 1800 s) for one fetch, extraction included.
- **job error message**: `error.message` on a job, readable by API clients; `error.code` is the stable part.

## Requirements

### R1 · Media is requested only once its format is available

The fetcher never requests a format's media before that format's `available_at` plus 1 s.
- **Given** a format whose `available_at` is 4.5 s ahead, **when** it is fetched, **then** the first media request is made after `available_at` + 1 s and the media streams.
- **Given** a format whose `available_at` passed 0.5 s ago, **when** it is fetched, **then** the first media request waits the remaining 0.5 s.
- **Given** a format whose `available_at` is missing or passed over 1 s ago, **when** it is fetched, **then** the media is requested without waiting.

### R2 · A wait past the deadline fails as timeout

A fetch whose wait would end after the fetch deadline fails at once as `timeout`, with the wait in seconds in its detail.
- **Given** `available_at` 60 s ahead and 30 s left before the deadline, **when** it is fetched, **then** it fails `timeout` without sleeping or requesting media, and the detail states the wait.

### R3 · An HTTP failure names its status and host

The detail of an HTTP failure is `HTTP <status> from <host>`, with no path or query.
- **Given** the media host answers 403, **when** the fetch fails, **then** the code is `unavailable` and the detail is `HTTP 403 from <media host>`.
- **Given** a host answers 429, **when** the fetch fails, **then** the code is `timeout`, as today, and the detail is `HTTP 429 from <host>`.

### R4 · The fetcher logs every failure it returns

Every fetch failure the fetcher returns before streaming is logged at WARNING with its code and full detail; request-validation replies are not fetch failures.
- **Given** a media host that answers 403, **when** the fetch fails, **then** the fetcher log has `unavailable` with `HTTP 403 from <host>`.

### R5 · A refused address never leaves the fetcher

A `refused_address` response carries only the detail `the URL leads to an address or scheme the fetcher refuses`.
- **Given** a `refused_address` failure whose detail names an address, **when** the fetcher responds, **then** the response and the job error message name no address, and the fetcher log does.

### R6 · The job error carries at most 300 characters of detail

The core puts at most 300 characters of the fetcher's detail into the job error message.
- **Given** a 1,000-character detail, **when** the job fails, **then** its error message holds the first 300 characters of it.

### R7 · The job error message carries the fetcher's detail

A URL job whose fetch fails before streaming gets the fetcher's code and detail in its error message.
- **Given** the fetcher returns `unavailable` with `HTTP 403 from <host>`, **when** the job fails, **then** its error message contains `unavailable: HTTP 403 from <host>`.

### R8 · A guard refusal fails as refused_address

A connection the address guard refuses before streaming starts, during extraction or the first media request, fails the fetch as `refused_address`, never as another code or a crash.
- **Given** a page that redirects to a refused address, **when** it is fetched, **then** it fails `refused_address`, which the core does not retry.
- **Given** a format whose media host is a refused address, **when** it is requested, **then** it fails `refused_address`.

## Decisions

### D1 · Sleep before the first media request, as yt-dlp does

Sleep in the backend until `available_at` + 1 s, after format selection and before the first
ranged request, and log the wait. The margin matches issue #7's measurement (206 at
`available_at` + 1 s) and yt-dlp's own rounding. The fetch subprocess logs the `mx_fetcher_yt_dlp`
logger only, to stderr, so the line reaches the container log and urllib3 never logs signed URLs.
Rejected: yt-dlp's downloader, which writes files. Retrying a 403, which can't tell a late format
from a refusal. Picking an available format: lower quality, and all may be late. Details: notes.md#d1

### D2 · Fail a too-long wait as `timeout`

A wait that would pass the deadline raises `timeout`, the deadline's own code, which the core retries
a bounded number of times with a fresh extraction. Rejected: a new code (contract change); sleeping
anyway (the process is killed at the deadline with a vaguer message).

### D3 · Detail is status and host, not the URL

Media URLs carry signatures and the client's IP in the query, so an HTTP failure's detail names
only the host. Rejected: the full URL (puts signed parameters in logs and jobs); the status alone
(would not say whether the page host or the media host refused, which #7 needed).

### D4 · The fetcher replaces refused-address detail at its single error exit

The server's `_error` logs the full detail, then returns R5's fixed text for `refused_address`.
Every fetch failure before streaming, in-process or from the subprocess, leaves through `_error`;
the crash that bypassed it is gone with R8. Rejected: scrubbing in the guard (the log needs the address); in the core (the
fetcher is the trust boundary); regex-scrubbing IPs (fragile, IPv6).

### D5 · The core shows `code: detail`

`FetchClient` writes `fetcher refused the URL (<code>: <detail>)`, its existing wording plus the
detail, skipping a detail equal to the code. Rejected: a separate job field (API change for a
diagnostic).

### D6 · Find guard refusals in yt-dlp's hidden errors

`_classify` also walks `NoSupportingHandlers.unexpected_errors`, where yt-dlp keeps the guard's
error, and returns `refused_address` with the guard's text as detail. `open` now classifies
yt-dlp's request errors too, not only `DownloadError`, so none crashes the subprocess. A handler
failure that isn't a guard refusal then gets a code instead of a retried crash; it is logged at
WARNING (R4). Rejected: matching the guard's text in messages (yt-dlp never puts it there);
catching every exception in `open` (would hide bugs as `unavailable`). Details: notes.md#d6

## Assumptions

- **Risk `rigorous`, trigger `security`**: D6 changes how address-guard refusals are classified,
  and API clients see more fetcher text (the Summary's main risk). No guard, network or cap changes. No public-contract trigger: fetcher codes, statuses and the
  error JSON shape stay the same, and job `error.code` is unchanged.
- Deploying in either order is safe. An old fetcher's detail never names an address, because its
  subprocess sent only the code. An old core ignores `detail`.
- Signed media URLs are only requested through `_request`, whose failures report status and host
  (D3). yt-dlp's other text that reaches a job is about the page the client submitted.
- `available_at` is wall-clock time; the wait uses `time.time()`, the deadline the monotonic clock.
  Details: notes.md#d1
- A fetch that fails per R2 and is retried gets a new `available_at` from a fresh extraction.
- Commit `270a8a4` on `fix/7-available-at` is the starting point; phase 01 task 3.3 recommits without its
  `Co-Authored-By` trailer, which this repository's commits don't use.

## Risks

- yt-dlp changes `available_at` units or meaning → a wait past the deadline fails fast with the
  wait in the detail (R2), after the job's 3 fetch attempts; a wrong wait inside the deadline sleeps
  up to 1800 s, then likely fails. No cap below the deadline, as in yt-dlp.
- YouTube refuses for other reasons after the wait → the job and log now show status and host.
- More fetcher text reaches API clients → host only (D3), refused addresses hidden (R5), cap (R6).
- D6 misses a refusal yt-dlp wraps some other way → it fails with another code, as today; R8's
  tests cover both known paths.

## Rollout & rollback

Rebuild and redeploy the fetcher image and the cpu worker, in either order; the API doesn't run
`FetchClient`. Only activity code changes, no workflow code, so jobs already running survive the
redeploy. Then submit the link from Why through `POST /api/v1/transcriptions/from-url`. Rollback:
redeploy the previous images; no data changes.

## Open questions

- None

## Impact

- Packages / directories: `fetchers/yt-dlp/` (backend, process, server, README, tests);
  `src/mx_transcription/workers/fetch_client.py`; `tests/test_fetch_media.py`, `tests/fakes/fetcher.py`
- Data: none
- Jobs / APIs: fetcher `POST /v1/fetch` error `detail`; `fetch_media` activity's job error message

## Links

- Issue #7 — the 403-before-`available_at` diagnosis, the measurements and the acceptance criteria.
- Issue #5 — the fetcher reads throttled media in ranged pieces of yt-dlp's `http_chunk_size`; the wait goes before the first piece.
- `docs/plans/2026-12-13-url-ingestion/` — added the fetcher and its address guard; refusals fail the job as `media_unavailable`.
- `fetchers/yt-dlp/README.md` — the fetcher's codes; `refused_address` is the code for a refused address, which R8 restores.
- `reviews.md` — the design review rounds, with each finding's resolution.

## Phases

| Phase | Title | Status | Tasks |
| --- | --- | --- | --- |
| 01 | Wait for availability and keep the cause | done | 12/12 |

## Decision log
