File read: /home/geo/develop/mx-transcription/docs/plans/2026-12-17-yt-dlp-available-at/plan.md. I read lines 1-40 first and stopped at "## Why" for Pass 1, then read the rest. The file ends at line 229 with an empty "## Decision log" heading.

## From the Summary
YouTube URL jobs fail as `media_unavailable` because the media URL returns 403 until the format's `available_at` time, a few seconds after extraction, and the fetcher requests the media straight away. The fetcher will sleep until `available_at` + 1 s, as yt-dlp does, and fail as `timeout` if that sleep would run past the fetch deadline. It will also log the real HTTP cause ("HTTP <status> from <host>") and pass it to the core, which puts up to 300 characters of it into the job's error message. A guard refusal of a redirect will fail as `refused_address` and will not crash, and the address stays out of the response. The main risk is that API clients see more fetcher text. Three things limit it: only the host is shown, refused addresses get a fixed text, and there is a length cap. Most of the work is in unpushed commit 270a8a4, and the plan checks it and adds R5 and R8.

## From the whole plan
The fetcher (an isolated yt-dlp service, one subprocess per fetch) will wait for the selected format's `available_at` + 1 s before its first ranged media request. If that wait would pass `FETCH_TIMEOUT_SEC`, it fails at once as `timeout`, and the core retries that with a fresh extraction. HTTP failures get the detail "HTTP <status> from <host>" with no path or query, because signed media URLs carry signatures and the client IP. The detail is passed from the subprocess to its parent, logged at WARNING, and returned in the error JSON. The core's `FetchClient` adds "<code>: <detail>", capped at 300 characters, to the job error message. Guard refusals that yt-dlp hides in `NoSupportingHandlers.unexpected_errors` are found and classified as `refused_address`. The server's single `_error` exit logs the full detail but returns a fixed text, so internal addresses never reach clients. Why: a real YouTube link failed with the cause lost, and refused redirects were misclassified or crashed and were then retried.

## How the existing system works, per this plan
The core (API plus cpu worker) calls the fetcher's `POST /v1/fetch`. The fetcher extracts, selects a format, and reads the media in ranged pieces (issue #5) right after extraction. `_classify` follows the exception chain and maps HTTP statuses to fetcher codes: 403 and other 4xx become `unavailable`, 408 and 429 become `timeout`. The error JSON has a `detail` field, but the subprocess sends its parent only the code, and the core ignores `detail` anyway. The job message is just "fetcher refused the URL (<code>)". The address guard refuses non-public addresses at every socket connect, and its error names the address. yt-dlp hides that error, so a refused redirect either shows up as `unsupported_url` or escapes `open` (which only catches `DownloadError`) as a crash. The core retries that crash as transient. Each URL job gets 3 fetch attempts.

## Summary vs plan
- Nit · Summary vs R8: the Summary covers only "a guard refusal of a redirect". R8 also covers a refusal during extraction and a media host that is itself refused (its second Given).
- Nit · Summary vs Assumptions: the Summary names leakage to API clients as the main risk. Assumptions justifies the `security` trigger with D6's reclassification of guard refusals, so the two disagree on what the security concern is.
- Nit · Summary: it says the wait fails as `timeout` but not that the core retries `timeout` with a fresh extraction (D2, Risks: 3 attempts). That matters for the cost noted in Risks.
- Nit · Summary: "this plan checks it and adds R5 and R8" leaves out the matching decisions (D4, D6) and D1's stderr logging setup, so it is unclear whether those are new or already in 270a8a4.

## Sections I couldn't paraphrase
None are Blockers. "Decision log" is empty (see item 6).

## Unexplained project-specific terms
- Nit · D6: `open` is used as if known (whose method? the backend's?), yet D6's crash fix depends on it.
- Nit · D4: "the server" and `_error`. The fetcher's HTTP server is never introduced, and the subprocess/server split is only implied.
- Nit · Assumptions: `_request` is never introduced (presumably the backend's ranged media request).
- Nit · D1 / Impact: "backend", "process" and "server" are used as fetcher modules without definition.
- Nit · D5: `FetchClient` is never introduced; only Impact's `fetch_client.py` hints at it.
- Nit · Impact: "`fetch_media` activity". It is unclear what an "activity" is here (a workflow engine?).
- Nit · Non-goals: "transport error" is not defined as a job outcome.
- Nit · Why / R8: the core's retry rules ("retries the crash as transient", "fails without a retry") are never stated, including which codes retry and which don't.

## Places where the parts don't connect
- Major · Decision log / frontmatter: the Decision log is empty, yet the frontmatter says `design_review: passed, rounds: 1`. None of the round-1 outcomes that are treated as settled (the contested and accepted items) are recorded, so a reader cannot see they were decided. "passed" also looks premature if round-1 fixes were just applied and another round is running.
- Nit · R5 vs R8: R5's fixed text says "the URL or a redirect leads to a refused address". For R8's second Given (the format's media host is refused), the media URL is neither the submitted URL nor a redirect, so the text is misleading in that case.
- Nit · What changes: "the detail crosses the subprocess" is a stated change with no decision describing how (Why says the subprocess sent only the code). This is presumably in 270a8a4, but the plan doesn't say.
- Nit · R8 Given 1: it asserts "the job fails without a retry", which relies on core retry behaviour the plan never states, and no requirement or decision covers it.
- Nit · Assumptions: "task 3.3 recommits..." uses a three-level task ID in a plan with a single phase 01. This is separate from the settled task-count point: the ID itself can't be mapped without the phase file.
- Nit · R6 before R7: the cap applies to a detail-in-message behaviour that R7 only introduces afterwards.
- Nit · D1: "The margin matches the measurement" does not say which measurement supports exactly 1 s. Why gives only the 4.5 s lead.

## Readability
- Nit · Summary: "The fetcher will keep `HTTP <status> from <host>`" needed a reread. "keep" probably means "record as the detail".
- Nit · D4: "...leaves through `_error` once R8 stops the crash" needed a reread. It means "after R8's fix, no failure bypasses `_error`".
- Nit · D6: "`open` classifies yt-dlp request errors, not only `DownloadError`, so none escapes as a crash" is hard to read without knowing `open`.
- Nit · D1: the "Rejected:" sentence is about 40 words with three nested parentheticals.
- Nit · Assumptions bullet 2 (deploy order) is about 35 words and packs two cases. Splitting it would help.
- Nit · Repeated fact: the mitigation trio (host only / R5 / cap) appears in the Summary, What changes and Risks. That is acceptable, but the Risks bullet adds nothing.
- Nit · R2 holds two rules: fail at once as `timeout`, and put the wait in the detail.
- Nit · R8's rule statement says nothing about retries, but its Given asserts no retry. R5's Given asserts that the log names the address, which is R4's rule.

## Outside the document
Not a finding about the document: the frontmatter says `risk: rigorous`, and Assumptions defends that with the `security` trigger. The background from the coordinator session says the user wanted low risk. Worth confirming with the user that the change to `rigorous` is intended.
