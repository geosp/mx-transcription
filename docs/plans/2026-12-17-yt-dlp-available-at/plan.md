---
title: Wait for YouTube media to become available before fetching it
status: closed
created: 2026-12-17
updated: 2026-12-18
risk: rigorous
triggers: [security]
design_review: { status: passed, rounds: 4, last: 2026-12-18 }
approved: 2026-12-17
adr_review: 2026-12-18
---

# Wait for YouTube media to become available before fetching it

## Summary

YouTube links fail as `media_unavailable` (issue #7): their media URLs answer 403 until the
format's **available_at**, a few seconds after extraction, and the fetcher requests the media at
once. The fetcher will sleep until `available_at` plus 1 s, as yt-dlp's own downloader does, and
fail as `timeout` if the wait would pass the fetch deadline.

The real cause (a 403 from the media host) reached no log or job. The fetcher will record
`HTTP <status> from <host>` as the failure's detail, log it, and send it to the core, which adds
up to 300 characters of it to the job's error message. An address-guard refusal before streaming
fails as `refused_address` instead of crashing the fetch, and the address never leaves the fetcher.

```text
extract ──▶ select format ──▶ wait until available_at (R1, R2) ──▶ ranged media requests
failure: backend detail ──▶ subprocess ──▶ fetcher log + JSON detail ──▶ core job error (R3–R8)
```

Main risk: API clients see more fetcher text. Mitigation (phase 02, after this plan's PR #8 leaked
raw yt-dlp text, redirect URLs included): the fetcher composes every detail itself, e.g. `the site
or its media is not supported (UnsupportedError)` (R9, D7), names hosts, never URLs (D3), hides
refused addresses (R5), and logs yt-dlp's own messages only at DEBUG (R10).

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
- Phase 02: every detail is written by the fetcher; yt-dlp's own messages are logged only at DEBUG;
  a failure after streaming starts is logged by code and detail, without a traceback.

### Non-goals

- No new error codes, HTTP statuses or retry rules, in the fetcher or the core.
- No change to format selection.
- The job's `source.url` still returns the submitted URL to its submitter, as today.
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
- **exception chain**: the `__cause__`/`__context__` links `_classify` follows inside yt-dlp's wrappers.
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

### R9 · Only fetcher-composed text leaves a failed fetch

A failure's detail is one the fetcher writes (listed in notes.md#d7) and never contains text from a third-party exception, in the response, the fetcher's WARNING lines (R4, R11) or the job error message.
- **Given** a submitted URL with a secret in its query that yt-dlp cannot handle, **when** the fetch fails `unsupported_url`, **then** the secret is in neither the response, the failure log nor the job error message.
- **Given** a URL that redirects to an unsupported page whose query holds a secret the submitted URL did not, **when** the fetch fails, **then** that secret is in neither the response, the failure log nor the job error message.
- **Given** a media request that fails with a non-HTTP yt-dlp error whose message holds a signed URL, **when** the fetch fails, **then** the detail names the failure without the URL.
- **Given** the media host answers 403, **when** the fetch fails, **then** the detail is still `HTTP 403 from <host>` (R3).

### R10 · yt-dlp's own messages are logged only at DEBUG

At any `LOG_LEVEL` above DEBUG (INFO by default), yt-dlp writes none of its messages to the fetch subprocess's stderr.
- **Given** the redirect of R9's second scenario and `LOG_LEVEL=INFO`, **when** the fetch fails, **then** the fetcher's stderr holds no part of the redirect URL's query.
- **Given** `LOG_LEVEL=DEBUG`, **when** a fetch fails on an unsupported page, **then** yt-dlp's error message is in the fetcher's stderr.

### R11 · A failure after streaming starts is logged without a traceback

A fetch that fails after its headers were sent logs its code and detail at WARNING, prints no traceback, and still ends the stream as a failure.
- **Given** a later media piece redirected to another scheme with a signed URL, **when** the fetch fails, **then** the fetcher's stderr has the code and detail and no part of the media URL's query, and the stream ends as a failure, as today.

## Decisions

### D1 · Sleep before the first media request, as yt-dlp does

Sleep in the backend until `available_at` + 1 s, after format selection and before the first
ranged request, and log the wait. The margin matches issue #7's measurement (206 at
`available_at` + 1 s) and yt-dlp's own rounding. The fetch subprocess logs the `mx_fetcher_yt_dlp`
logger only, to stderr, so the line reaches the container log and urllib3 never logs signed URLs.
Rejected: yt-dlp's downloader, retrying a 403, picking an available format (notes.md#d1).

### D2 · Fail a too-long wait as `timeout`

A wait that would pass the deadline raises `timeout`, the deadline's own code, which the core retries
a bounded number of times with a fresh extraction. Rejected: a new code (contract change); sleeping
anyway (the process is killed at the deadline with a vaguer message).

### D3 · Detail is status and host, not the URL

Media URLs carry signatures and the client's IP in the query, so an HTTP failure's detail names
only the host. Rejected: the full URL (puts signed parameters in logs and jobs); the status alone
(would not say whether the page host or the media host refused, which #7 needed).

### D4 · The fetcher replaces refused-address detail at its single error exit

The server's `_error`, which every fetch failure before streaming leaves through, logs the full
detail, then returns R5's fixed text for `refused_address`. Rejected: scrubbing in the guard (the
log needs the address) or the core (the fetcher is the trust boundary); regexes (fragile, IPv6).

### D5 · The core shows `code: detail`

`FetchClient` writes `fetcher refused the URL (<code>: <detail>)`, skipping a detail equal to the
code; a retried job keeps its last attempt's. Rejected: a separate job field (API change).

### D6 · Find guard refusals in yt-dlp's hidden errors

`_classify` also walks `NoSupportingHandlers.unexpected_errors`, where yt-dlp keeps the guard's
error, and returns `refused_address` with the guard's text as detail. `open` now classifies
yt-dlp's request errors too, not only `DownloadError`, so none crashes the subprocess. Another
handler failure gets the fallback code (`unavailable` or `unsupported_url`), logged (R4) and not
retried, since a non-transport error recurs. Rejected alternatives: notes.md#d6

### D7 · Compose each detail from the classification

`_classify` keeps using yt-dlp's message to choose the code: when nothing more specific matched, its
fallbacks pick `unsupported_url` if the message says the URL or formats are unsupported, else
`unavailable`. Their detail becomes a fixed phrase for the code plus the type name of the last
yt-dlp exception the chain walk visits, e.g. `the site or its media is not supported (UnsupportedError)`. HTTP and other fixed
details stay. The guard's text is the fetcher's own, so it stays the `refused_address` detail,
logged and replaced at `_error` (D4). Rejected: regex redaction (misses forms nobody listed);
dropping the detail (loses what #7 needed); R6's cap (hides nothing). Details: notes.md#d7

### D8 · Log yt-dlp's messages at DEBUG

yt-dlp's `logger` option receives every message it would print. The fetcher passes one that writes
them all at DEBUG to `mx_fetcher_yt_dlp.yt_dlp`, so at the default `LOG_LEVEL=INFO` none reaches
stderr, while `DownloadError` is still raised. An operator chasing a non-HTTP failure sets DEBUG and
sees yt-dlp's reason, URLs included. Rejected: discarding them (nothing would say why most YouTube
refusals failed); discarding all stderr (hides the fetcher's log); pattern filters. Details: notes.md#d8

### D9 · Catch failures in the streaming loop

The fetch subprocess catches a `FetchError` from its chunk loop, logs it like R4, and exits with
status 1, as an uncaught exception does, so the parent's handling is unchanged. Failed requests
and body reads are classified into a `FetchError` (`_request`, `_read`); a deadline kill, which the
parent's timer always makes first, is logged by the parent as `timeout`. Rejected: leaving tracebacks (they print yt-dlp's
chained text, signed URLs included); a channel to the job after the headers (the Non-goal). Details: notes.md#d9

## Assumptions

- **Risk `rigorous`, trigger `security`**: D6 changes how address-guard refusals are classified,
  and API clients see more fetcher text (the Summary's main risk). No guard, network or cap changes. No public-contract trigger: fetcher codes, statuses and the
  error JSON shape stay the same, and job `error.code` is unchanged.
- Deploying in either order is safe. An old fetcher's detail never names an address, because its
  subprocess sent only the code. An old core ignores `detail`.
- ~~yt-dlp's other text that reaches a job is about the submitted page.~~ Wrong (PR #8 review):
  it can hold a redirect target's full URL (notes.md#d7). Replaced by R9 and D7.
- `available_at` is wall-clock time; the wait uses `time.time()`, the deadline the monotonic clock.
  Details: notes.md#d1
- A fetch that fails per R2 and is retried gets a new `available_at` from a fresh extraction.

## Risks

- yt-dlp changes `available_at`'s meaning → a wait past the deadline fails fast (R2); a wrong wait
  inside it sleeps up to 1800 s, then likely fails. No cap below the deadline, as in yt-dlp.
- YouTube refuses for other reasons after the wait → the job and log now show status and host.
- More fetcher text reaches API clients → composed details only (R9, D7), host only (D3),
  refused addresses hidden (R5).
- Non-HTTP failures read alike at INFO (most are `ExtractorError`) → the detail still names the
  code and the type; `LOG_LEVEL=DEBUG` shows yt-dlp's reason, URLs included, so it is for diagnosis (D8).
- A fetch subprocess that crashes on an exception other than `FetchError` prints Python's traceback,
  with its text, to stderr → such crashes are bugs; expected failures are caught (R8, R11).
- D6 misses a refusal yt-dlp wraps some other way → it fails with another code, as today; R8's
  tests cover both known paths.

## Rollout & rollback

PR #8 carries both phases, so phase 01 (live only locally) never ships alone. Redeploy the fetcher
and cpu worker in either order; phase 02 changes only the fetcher, and no workflow code changes.
Then submit the link from Why, and, at INFO, an unsupported URL with a made-up token in its query,
which must not appear in its job error or the fetcher's log. Re-run the job check of Impact › Data
and cut any hit back to `fetcher refused the URL (<code>)`. Rollback: rebuild both from `main`; each
build overwrites the image tag, so no earlier image is kept.

## Open questions

- None

## Impact

- Packages / directories: `fetchers/yt-dlp/` (backend, process, server, README, tests);
  `src/mx_transcription/workers/fetch_client.py`; `tests/test_fetch_media.py`, `tests/fakes/fetcher.py`
- Data: none. Jobs failed on the local deployment since phase 01 hold no fetcher detail (checked
  2026-12-18: 3 jobs, none with one); Rollout re-checks after the redeploy.
- Jobs / APIs: fetcher `POST /v1/fetch` error `detail`; `fetch_media` activity's job error message

## Links

- Issue #7 — the 403-before-`available_at` diagnosis, the measurements and the acceptance criteria.
- Issue #5 — the fetcher reads throttled media in ranged pieces of yt-dlp's `http_chunk_size`; the wait goes before the first piece.
- `docs/plans/2026-12-13-url-ingestion/` — added the fetcher and its address guard; refusals fail the job as `media_unavailable`.
- `fetchers/yt-dlp/README.md` — the fetcher's codes; `refused_address` is the code for a refused address, which R8 extends to redirects and media hosts.
- `reviews.md` — the design review rounds, with each finding's resolution.

## Phases

| Phase | Title | Status | Tasks |
| --- | --- | --- | --- |
| 01 | Wait for availability and keep the cause | done | 12/12 |
| 02 | Keep third-party text inside the fetcher | done | 8/8 |

## Decision log

- 2026-12-17 · Assumption on yt-dlp's non-HTTP text found wrong in PR #8's review (finding P1): raw exception text, including redirect URLs, reached jobs. Added R9, R10, D7, D8 and phase 02; design review due again.
- 2026-12-18 · Design review round 3: yt-dlp's messages go to a DEBUG logger instead of being discarded (D8, R10); D6 names the code for other handler failures; D7 exempts the guard's text; Rollout rewritten.
- 2026-12-18 · Design review round 4: R11 and D9 catch failures after streaming starts (signed URLs in tracebacks); D7 names the fallbacks; R10's level fixed; Rollout re-checks stored job errors.
- 2026-12-18 · During phase 02's apply: R11's scenario uses a redirect to another scheme (a refused connection's text holds no URL with yt-dlp's requests handler); D7 names the last *yt-dlp* exception in the chain, the outer exception only when none is.
- 2026-12-18 · Impl review round 1: D9 also classifies body reads (`_read`), since a dropped or stalled read is not a bug.
- 2026-12-18 · Impl review round 2: the parent logs a deadline kill after streaming starts (D9); `too_long` rounds its duration up.
