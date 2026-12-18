Review of /home/geo/develop/mx-transcription/docs/plans/2026-12-17-yt-dlp-available-at/plan.md. I read only this file and opened none of the files it links to.

## From the Summary

YouTube URLs fail as `media_unavailable` because the media URL returns 403 until the format's `available_at` time, and the fetcher asks for the media straight away. The fix makes the fetcher wait until `available_at` + 1 s, and fail as `timeout` if that wait would pass the fetch deadline. The real cause also gets recorded: an `HTTP <status> from <host>` detail is logged and sent to the core, which adds up to 300 characters of it to the job error. Address-guard refusals become a clean `refused_address` instead of a crash. The main risk is that API clients now see fetcher text. The answer is that the fetcher writes every detail itself and never passes on third-party exception text; phase 02 adds this after PR #8's review found raw yt-dlp text, including redirect URLs, getting out.

## From the whole plan

Phase 01 (done) adds four things. The yt-dlp fetcher waits for a format's `available_at` before its first ranged media request. An HTTP failure gets a status-and-host detail, which crosses the subprocess, is logged at WARNING, goes into the error JSON and ends up in the job's error message, capped at 300 characters. Address-guard refusals hidden inside yt-dlp's errors are found and returned as `refused_address` with fixed text. Phase 02 (draft) exists because the plan had assumed yt-dlp's non-HTTP text only ever described the submitted page, and the PR #8 review showed that was wrong. It builds every non-HTTP detail from a fixed phrase per code plus the yt-dlp exception type name (R9, D7). It also gives yt-dlp a logger that throws its messages away, so raw URLs never reach the subprocess's stderr (R10, D8). The goals are to diagnose issue #7-style failures without leaking signed URLs, tokens or internal addresses.

## How the existing system works, per this plan

The core (API plus a cpu worker) calls an isolated yt-dlp fetcher service through `FetchClient`, inside the `fetch_media` Temporal activity. That activity makes up to 3 attempts and retries only `timeout`, a 5xx with no code, and transport errors. Each fetch runs in its own subprocess within an 1800 s deadline. It extracts the page, picks a format and requests the media at once, in ranged pieces. `_classify` follows the exception chain and turns HTTP errors into codes (403 and other 4xx become `unavailable`; 408 and 429 become `timeout`). The subprocess sends its parent only the code, and the core ignores `detail` anyway. An address guard checks every socket connect, but yt-dlp hides the guard's error, so a redirect to a private address ends up as `unsupported_url` or a crash, and the core retries the crash.

## Summary vs plan

- Major (frontmatter vs Phases table and Decision log): the frontmatter says `status: implemented` and `approved: 2026-12-17`. The Phases table shows phase 02 as `draft 0/7`, the Decision log says "design review due again", and `design_review` says `changes-requested`. A reader can't tell whether phase 02 is approved to implement. This is not the already-decided "methodology terms" point: it is a contradiction about the plan's state, not an unexplained field.
- Nit (Summary, paragraph 2): "Any address-guard refusal will fail as `refused_address`" is broader than R8 and the Non-goals, which limit this to before streaming (extraction or the first media request).
- Nit (Summary, last paragraph): it says phase 02 adds R10 but never says what R10 does (keep yt-dlp's own output out of stderr). The mitigation sentence covers only R9, D7, D3 and R5.
- Nit (Summary, paragraph 2): it gives only the HTTP detail format. Non-HTTP failures get D7's "fixed phrase (ExceptionType)" format, which the Summary only hints at with "composes every detail from its own classification".

## Sections I couldn't paraphrase

None. Every section could be put in my own words, so there are no Blockers here.

## Unexplained terms

- Nit (D6): `NoSupportingHandlers.unexpected_errors` is described only as "where yt-dlp keeps the guard's error". What it is and when it fills is in notes.md#d6.
- Nit (Terms, "detail"): `FetchError` is named but never defined (where it lives, who raises it).
- Nit (R4): "request-validation replies" is not defined. I assume these are the 4xx replies to bad requests, but the plan doesn't say.
- Nit (Summary, Assumptions, Decision log): "PR #8" and "finding P1" are never introduced. The reader has to guess that PR #8 is phase 01's PR.
- Nit (D1): "yt-dlp's own rounding" is unexplained and left to notes.md#d1.
- Nit (Assumptions): "phase 01 task 3.3" points into a phase file. That is acceptable given tasks live there, but it only makes sense with that file open.

## Places where the parts don't connect

- Major (D6 vs D7, R9, R4, R5): D6 says `_classify` returns `refused_address` "with the guard's text as detail". D7 says every detail is "a fixed phrase for that code plus the name of the yt-dlp exception type", and the only exception it names is HTTP. R9 bans exception text from "the fetcher's failure log", while R5 and D4 require that log to name the address. The plan never says whether the guard's error counts as third-party (it reaches `_classify` wrapped inside yt-dlp's errors) or whether `refused_address` is exempt from D7. Someone implementing D7 literally would delete the address from the log and break R5. Someone reading R9 literally would call D4's full-detail log line a violation. D7 needs an explicit carve-out that says `refused_address` keeps the guard's text, R5 replaces it at `_error`, and only the log keeps it.
- Major (D6 vs Non-goals and the core retry term): D6 says "A handler failure that isn't a guard refusal then gets a code instead of a retried crash". Under "core retry", any code other than `timeout` fails the job at once, so failures that used to be retried now aren't. The Non-goals say "No new ... retry rules". That is technically true, since the rules are unchanged, but the outcome for these failures changes. D6 never names which code they get, so a reader can't confirm what happens to retries. The plan needs to name the code and say whether losing the retry is intended.
- Nit (R9 body vs R2): R9 says every detail is "composed ... from its classification", but R2's detail carries a computed wait in seconds. It is still fetcher-written text, but not "from its classification". "Composed by the fetcher" alone would cover both.
- Nit (D7): it doesn't say which exception type name is used when the chain is wrapped (outer `DownloadError` or the innermost type). The example shows an inner type, `UnsupportedError`. It also doesn't say what happens when the innermost exception is not a yt-dlp type.
- Nit (D8): R10 rests entirely on the claim that yt-dlp's `logger` option "receives every message it would print". No evidence is linked (D7 links notes.md#d7; D8 links nothing), and it isn't listed under Assumptions, though the last unverified yt-dlp claim turned out wrong. R10's test would catch a gap, so this is a Nit.
- Nit (Assumptions, commit `270a8a4`): this describes phase 01's starting point and is now historical. No starting point or branch is given for phase 02.
- Nit (Rollout & rollback): the only check after deploy is the transcription from Why. Nothing checks R9 or R10 in the deployed logs, for example that a failed fetch leaves no URL query in the container log.

## Readability

- Nit (R8 body): "before streaming starts, during extraction or the first media request" reads like three alternatives when it is one condition followed by its two cases. I had to reread it.
- Nit (R9 body): it holds two rules (the fetcher writes the detail; no third-party text appears in three places). The second follows from the first, so one could go.
- Nit (R9 scenarios): scenario 1 lists three places ("response, failure log, job error"), while scenario 2 says "nowhere outside yt-dlp". The scope is phrased differently for the same requirement.
- Nit (D1): the logging setup (only the `mx_fetcher_yt_dlp` logger, to stderr, so urllib3 never logs signed URLs) is a separate decision tucked inside the sleep decision.
- Nit (D4): "the crash that bypassed it is gone with R8" only makes sense if you remember Why bullet 3. I had to reread it.
- Nit (Risks, bullet 1): about 45 words in one sentence with two outcomes separated by a semicolon. I had to reread it.
- Nit (Summary, Assumptions bullet 1, Risks bullet 3): "API clients see more fetcher text" and its mitigation are stated three times.
