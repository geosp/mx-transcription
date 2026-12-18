Design review of /home/geo/develop/mx-transcription/docs/plans/2026-12-17-yt-dlp-available-at/plan.md. I read only that file and opened none of the files it links to.

## From the Summary

YouTube media URLs now return 403 until a time that yt-dlp reports as `available_at`. The fetcher asks for the media straight away, so every YouTube link fails. The fix makes the fetcher sleep until that time before its first media request, and fail as `timeout` if the wait would run past the fetch deadline. A second change keeps the real cause of a failure (`HTTP <status> from <host>`) instead of dropping it: the fetcher logs it and the core puts it into the job's error message. The main risk is that API clients now see fetcher error text. The address guard's messages contain internal IPs, so refused-address failures must not pass that text outside the fetcher.

## From the whole plan

The yt-dlp fetcher will sleep until the selected format's `available_at` plus 1 s, after format selection and before the first ranged request. If that wait would end after `FETCH_TIMEOUT_SEC`, it fails at once with the existing `timeout` code, which the core already retries with a fresh extraction. Error details are kept the whole way through: HTTP failures become `HTTP <status> from <host>` (never the URL, which holds signatures and the client IP), the server's `_error` logs them at WARNING, and the error JSON returns them. The core's `FetchClient` then writes `fetcher refused the URL (<code>: <detail>)`, with the detail capped at 300 characters. For `refused_address`, `_error` swaps in a fixed text so internal IPs stay in the fetcher's log. The motivation is issue #7: every YouTube job failed, and finding the 403 took a reproduction inside the container.

## How the existing system works, per this plan

The fetcher is a separate service (`fetchers/yt-dlp/`, `POST /v1/fetch`). It runs each fetch in its own subprocess, picks the best audio-only format, and streams the media in ranged pieces (issue #5) under a byte cap and a deadline; the process is killed when the deadline passes. On failure, `_classify` maps every 4xx to a bare `unavailable` (429 apparently to `timeout`), and the subprocess passes only the code to the server. The server returns `{"code","detail"}`, but the core's `FetchClient` ignores `detail`, so the job error shows only the code. An address guard refuses connections to non-public addresses, and its message names the IP.

## Summary vs plan

- Major (Summary, main-risk paragraph): The Summary implies the only new client-visible text is `HTTP <status> from <host>` plus the refused-address case. The plan also lets free yt-dlp error text through, up to 300 characters (Assumptions bullet 4; R6's 1,000-character example). That is a larger exposure, and the Summary never mentions it or the cap.
- Major (Summary): The Summary doesn't say that commit `270a8a4` already implements most tasks, lacks R5, and needs its `Co-Authored-By` trailer dealt with (Assumptions bullet 5). The implementer needs to know this before starting.
- Major (Summary vs Assumptions): The Summary says the error is lost before reaching any log or job. Assumptions calls R5 "today's guarantee" because "no detail crossed the subprocess", but What changes and Assumptions also say `detail` "was already sent". The Summary gives no hint of how the old behaviour already worked.
- Nit (Summary para 1): The Summary says "sleep until `available_at`", but D1 says `available_at` + 1 s.
- Nit (Summary para 1): The Summary uses `media_unavailable`, but everywhere else the code is `unavailable`. The plan never says how the two relate.
- Nit (Summary para 1): "Every YouTube link fails", while Why gives evidence for one link.

## Sections I couldn't paraphrase (Blockers)

- None. I could paraphrase every section. Phases is the closest: it says "0/11" tasks, but no task appears in this file (see the connection findings below).

## Undefined project-specific terms

- Major (Summary, R5, D4): "address guard" / "guard" and the code `refused_address` are central to R5, but Terms doesn't define them. Only the Links entry hints at them ("never dials a non-public address").
- Major (R5 scenario 2, D4): "an extractor that drops the exception chain" assumes the reader knows that `_classify` detects `refused_address` by walking the exception chain. The plan never says this.
- Nit (Summary): `media_unavailable` is never defined (see above).
- Nit (Why, D4, D5): `_classify`, `_error`, `FetchClient` and `FetchError` appear without a stated role or file. Only their behaviour can be inferred.
- Nit (throughout): "the core" is never defined. It seems to mean the main app (API plus cpu worker) as opposed to the fetcher.
- Nit (Impact): "backend, process, server" modules are listed without their roles.
- Nit (Impact): "`fetch_media` activity". It's unclear what an activity is (a workflow engine?).
- Nit (Assumptions bullet 5): "`apply`" (a methodology step?) is unexplained.
- Nit (front matter, Assumptions bullet 1): `risk: lightweight`, `triggers` and "Risk `lightweight`, no triggers" are methodology terms the plan doesn't explain.
- Nit (Rollout): "cpu worker" is unexplained.

## Places where the parts don't connect

- Major (Risks bullet 1 vs R2/R4): The risk is said to be mitigated because a timeout fails "with the wait in the detail". No requirement or decision says the timeout detail includes the wait. R2 only requires the `timeout` code.
- Major (D3 vs Assumptions bullet 4 / R6): D3's goal is to keep signed URLs and the client IP out of logs and jobs. Its only mechanism is R3, which covers HTTP failures. Other yt-dlp error text, which may contain URLs, is allowed into the job message with no scrub rule.
- Major (Assumptions bullet 1 vs D4, Why, Rollout): The low-risk argument rests on "before this change no detail crossed the subprocess". D4 says in-process failures also leave through `_error`, and the plan says `detail` was already sent, but never says what in-process details contained before. If an old fetcher could already put an IP into `detail`, then "deploy in either order" (new core, old fetcher) could leak it. The plan doesn't address this.
- Major (Phases, Assumptions bullet 5): The phase has 11 tasks, none of them in this file. Commit `270a8a4` "implements most tasks", yet the status reads 0/11. An implementer can't tell which work is done, beyond "it lacks R5".
- Major (R5 scenario 2): This scenario tests a rule (the guard's message text maps to `refused_address`) that R5's own statement doesn't contain. The rule appears only in D4.
- Nit (R2, Assumptions bullet 2): The plan doesn't say how the backend learns the time left before the deadline, or how a `time.time()` wait is compared with a monotonic deadline.
- Nit (R2 vs D1): The plan doesn't say whether the 1 s margin counts toward the "would pass the deadline" test.
- Nit (R5): The "fixed text" is never given, so tests and docs can't match on it.
- Nit (R3): The scenario that maps 429 to `timeout` reads like a new rule. Only Non-goals ("no new retry rules") suggests it is existing behaviour.
- Nit (Rollout vs D5): "a new core with an old fetcher shows the code alone" only makes sense if the reader infers from D5 that an old fetcher's detail equals the code.
- Nit (Assumptions bullet 5): The `Co-Authored-By` trailer is flagged, but no action (amend? remove?) is stated.
- Nit (D5): "fetcher refused the URL" also wraps failures like `timeout`, where "refused" is misleading. The plan doesn't say whether this wording is existing text or new.

## Readability

- Nit (Summary, final sentence): "so a refused address never sends its text outside the fetcher". Addresses don't send text, and "so" reads as a consequence instead of a rule. I had to reread it.
- Nit (D1 "Rejected:" sentence): About 50 words with three nested parentheticals.
- Nit (D3 "Rejected:"): "loses which host refused, the page or the media host, the question #7 needed answered". I had to reread it.
- Nit (Assumptions bullet 1): A dense run of claims about security, contract and concurrency, with a parenthetical inside a semicolon list.
- Nit (Why vs front matter): The incident is dated 2026-12-18 ~01:43 UTC, but the plan was created on 2026-12-17. It's probably a timezone difference, but it reads as an error.
- Nit (Why, What changes, Assumptions): "`detail` was already sent / FetchClient ignored it" is stated three times in different words.
- Nit (R3): The requirement holds two rules (the detail format, and never including the path or query).
- Nit (R4): The requirement holds two rules in two components (fetcher WARNING log, and the job error message).
- Nit (R5): The requirement holds three rules (fixed text, address only in the log, and the dropped-chain classification in scenario 2).
