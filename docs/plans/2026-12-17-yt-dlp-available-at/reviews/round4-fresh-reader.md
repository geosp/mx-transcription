File read: /home/geo/develop/mx-transcription/docs/plans/2026-12-17-yt-dlp-available-at/plan.md. I opened nothing else.

## From the Summary

YouTube links fail as `media_unavailable` because the fetcher asks for the media straight after extraction, and YouTube answers 403 until the format's `available_at` time. The fetcher will now wait until `available_at` + 1 s, or fail as `timeout` if that wait would run past the fetch deadline. It will also stop losing failure causes. HTTP failures get a detail of the form `HTTP <status> from <host>`, which is logged and passed to the core, and the core puts up to 300 characters of it in the job's error message. An address-guard refusal will fail cleanly as `refused_address` without exposing the address. The main risk is that API clients now see fetcher text. The mitigation is that the fetcher writes every detail itself, names hosts and never URLs, hides refused addresses, and keeps yt-dlp's raw messages at DEBUG.

## From the whole plan

Two phases fix issue #7. Phase 01 is done and has only run locally. It makes the fetcher sleep until a format's `available_at` + 1 s, and fail fast as `timeout` if the wait would pass the deadline. It also carries a failure detail out of the fetch subprocess: the detail is logged at WARNING, returned in the error JSON, and shown in the job error as `code: detail`, capped at 300 characters. It finds guard refusals that yt-dlp hides, so they fail as `refused_address` (a fixed detail goes out; the address is logged), and it stops yt-dlp request errors from crashing the subprocess. Phase 02 is a draft. It was added after the PR #8 review found raw yt-dlp text, redirect URLs included, reaching jobs. It makes `_classify` return only fetcher-written details (a fixed phrase plus the exception type name), and sends yt-dlp's own messages to a DEBUG-only logger.

## How the existing system works, per this plan

The core is the API plus a cpu worker. It calls the isolated fetcher service through `FetchClient`, inside the Temporal activity `fetch_media`. That activity makes up to 3 attempts and retries `timeout`, a 5xx without a code, and transport errors. The fetcher runs each fetch in its own subprocess. yt-dlp extracts and selects a format, and the fetcher reads the media in ranged pieces, with an address guard checking every socket connect. `_classify` maps errors to fetcher codes: 403 and other 4xx become `unavailable`, and 408/429 become `timeout`. The subprocess passes only the code to its parent, so the cause is lost, and the core ignores `detail` anyway. When a redirect leads to a private address, yt-dlp hides the guard's error, so the fetch shows up as `unsupported_url` or as a crash, and the core retries the crash as transient.

## Summary vs plan

- Nit · Summary vs Why: the Summary says a guard refusal used to crash the fetch. Why says it failed as `unsupported_url` *or* crashed. The Summary leaves out the misclassification case.
- Nit · Summary vs Non-goals: "The real cause … reached no log or job. The fetcher will record `HTTP <status> from <host>`…" reads as if every 403 will now show up. Failures after streaming starts, such as a 403 on a later piece, still arrive as a bare transport error.
- Nit · Summary: nothing says phase 01 is already done and live locally, or that only phase 02 is still to do. A Summary-only reader can't tell how much of this is implemented.

## Sections I could not paraphrase

None. R10's wording is a problem (see Readability), but D8 makes the intent recoverable.

## Undefined project-specific terms

- Major · D6 "fallback code", D7 "its two fallbacks": `_classify`'s fallbacks are never introduced. D6 names two codes (`unavailable` or `unsupported_url`) but not which one applies when. R9's guarantee depends on these paths.
- Major · D7 "HTTP and other fixed details stay": the full set of details the fetcher can emit is never listed. R9 says every detail is fetcher-written, but a reader can't check that without the list (R2's wait text, R5's text, R3's format, the two fallback phrases, and anything else?).
- Nit · R9 "the fetcher's failure log": not defined. Presumably the R4 WARNING line, as opposed to the D8 DEBUG output, which per D8 does contain URLs.
- Nit · Non-goals / core retry "transport error": not defined (a connection break between core and fetcher? a mid-stream failure?).
- Nit · D6 "handler failure", "non-transport error recurs": not explained.
- Nit · Decision log "finding P1": a reviews.md ID used with no explanation.
- Nit · `ExtractorError`, `UnsupportedError`, `DownloadError` (D7, D8, Risks): yt-dlp exception types used without saying how they relate (outer vs deepest in the chain).
- Nit · `LOG_LEVEL` (R10, D8): never says which process reads it (the server, the subprocess, or both) or what the default is, beyond D8's "default INFO".

## Places where parts don't connect

- Major · What changes: the list covers only phase 01. It leaves out fetcher-written details (R9/D7) and DEBUG-only yt-dlp logging (R10/D8), which together are all of phase 02.
- Nit · R9 scenario 1 vs Non-goals: R9 keeps a secret in the *submitted* URL's query out of the job error message. The Non-goals accept that `source.url` hands that same URL back to the same submitter. The plan never says who else reads job error messages, so the job-error part of this scenario has no stated goal. The log part is clear.
- Nit · Rollout: "a made-up token … must not appear in … the fetcher's log" only holds at `LOG_LEVEL=INFO`. Per D8, at DEBUG it will appear. The check should name the level.
- Nit · R7/D5 with core retries: the plan doesn't say which attempt's detail ends up in the job error when a retried code (`timeout`) fails all 3 attempts.
- Nit · Links, README entry: "which R8 restores" suggests `refused_address` once worked for these paths. Why says redirect refusals never failed that way.
- Nit · Frontmatter `design_review: { status: changes-requested, last: 2026-12-17 }` and `approved: 2026-12-17` vs Decision log "2026-12-18 · Design review round 3": the dates disagree. It's also unclear whether phase 02 is approved to start. This is new evidence beyond the settled "frontmatter is tool metadata" point, because it contradicts the plan body.
- Nit · Risks, traceback bullet vs R9: an unexpected crash prints exception text to stderr. The bullet admits this, but R9's "never" reads as absolute. R9 could say "except crashes (Risks)".

## Readability

- Major · R10 statement: "Below the DEBUG log level, yt-dlp writes none of its messages…" In Python logging, DEBUG is the lowest named level, so "below DEBUG" literally means *more* verbose, which is the opposite of the intent. It should say something like "At any level above DEBUG (INFO or higher)". The statement also says "fetch subprocess's stderr" while the scenarios say "fetcher's stderr".
- Nit · R10: the second scenario adds a rule the statement doesn't have (at DEBUG, yt-dlp's message *must* appear).
- Nit · R5: the scenario adds a second rule ("the fetcher log does" name the address) that the statement doesn't have.
- Nit · R8 scenario 1: adds core behaviour ("which the core does not retry") to a fetcher requirement.
- Nit · D7 first sentence: about 45 words with an inline example and a "never" clause; I had to read it twice.
- Nit · D6 "logged (R4) and not retried, since a non-transport error recurs": a compressed justification; I had to read it twice.
- Nit · Rollout repeats "Deploying in either order is safe" from Assumptions, and Assumptions' "no public-contract trigger" restates Non-goals' "no new error codes or statuses".
- Nit · R9 scenario 3 "the detail names the failure without the URL": "names the failure" is vague next to D7's exact format.

I did not re-raise any of the settled items.
