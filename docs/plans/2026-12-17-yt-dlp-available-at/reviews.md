# Reviews · Wait for YouTube media to become available before fetching it

## 2026-12-17 · design-review · whole plan · round 1 · changes-requested
Reviewers: fresh reader ✅ · codebase fit ✅ · zoom out ✅

| ID | Sev | Lens | Finding | Resolution |
| --- | --- | --- | --- | --- |
| F1 | Major | codebase fit | Guard refusals arrive as `NoSupportingHandlers` with no chain (yt-dlp `networking/common.py:118-130`): media path gives `unsupported_url`, extraction path crashes the subprocess (500, retried as transient). notes#d4 paths, task 2.2 match text and R5's scenarios don't hold | fixed: engineer chose to fix here — new R8 and D6, notes.md#d6 replaces #d4, task 2.2 rewritten with a real guarded test, R5 reduced to one rule; trigger `security`, risk `rigorous` |
| F2 | Major | codebase fit, zoom out | The wait's INFO log runs in the fetch subprocess, which configures no logging, so it is dropped; task 3.2's Verify will fail | fixed: D1 and task 1.2 set up subprocess logging to stderr; notes.md#d1 |
| F3 | Major | zoom out, codebase fit | R4 and the phase Goal claim every failure keeps its cause; failures after streaming starts still reach the job as `fetch failed (RemoteProtocolError)` | fixed: R4/R7 limited to failures before streaming; Non-goals and phase Goal |
| F4 | Major | fresh reader | Risks › 1 relies on "the wait in the detail", which no requirement states | fixed: R2 requires the wait in the detail |
| F5 | Major | fresh reader | D3's aim (no URLs in jobs) has no mechanism for yt-dlp's other error text that reaches the job | fixed: Assumptions (signed URLs only through `_request`); D3 scoped to HTTP failures |
| F6 | Major | fresh reader | Assumptions › 1 / Rollout: "no detail crossed the subprocess" vs "`detail` was already sent"; deploy-in-any-order safety not argued | fixed: Assumptions (old fetcher's detail equals its code, either deploy order safe) |
| F7 | Major | fresh reader | Summary omits the yt-dlp free text reaching jobs (and its cap), and that commit 270a8a4 already implements most tasks | fixed: Summary names the 300-character cap and commit 270a8a4 |
| F8 | Major | fresh reader | Summary/Why say the cause was lost, Assumptions say `detail` was already sent; how the old path worked is unclear | fixed: Why states once how detail was dropped |
| F9 | Major | fresh reader | "address guard", `refused_address`, "exception chain" used but not in Terms | fixed: Terms add address guard, fetcher code, exception chain, core |
| F10 | Major | fresh reader | Phases shows 0/11 with no tasks in plan.md while a commit "implements most tasks" | contested: tasks live in the phase file by design; Assumptions and the phase file say what 270a8a4 covers |
| N1 | Nit | zoom out | D1: margin applies only when `available_at` is ahead; compare `available_at + margin` with now | fixed: R1 scenario for 0.5 s past; task 1.1 compares `available_at` + 1 s with now |
| N2 | Nit | zoom out | Task 2.2: guard-text match order vs the transient fallback unstated | fixed: moot, text matching dropped with F1 |
| N3 | Nit | codebase fit, zoom out | Task 3.1: `uv run mypy src` cannot measure the tests' error count | fixed: task 3.1 names `uv run mypy src tests` |
| N4 | Nit | codebase fit | Why: "every 4xx" was not bare `unavailable`; 408/429 were `timeout` | fixed: Why |
| N5 | Nit | zoom out | Risks › 1: a units change burns the core's 3-attempt retry budget | fixed: Risks › 1 |
| N6 | Nit | fresh reader | Summary says "until `available_at`", D1 adds 1 s | fixed: Summary |
| N7 | Nit | fresh reader | `media_unavailable` (job code) vs `unavailable` (fetcher code) never related | fixed: Terms › fetcher code |
| N8 | Nit | fresh reader | "Every YouTube link fails" from one link's evidence | fixed: Summary says YouTube links |
| N9 | Nit | fresh reader | "core", "cpu worker", "activity", roles of `_classify`/`_error`/`FetchClient` undefined | fixed: Terms › core |
| N10 | Nit | fresh reader | R5's fixed text never given | fixed: R5 gives the text |
| N11 | Nit | fresh reader | R3's 429→`timeout` reads as a new rule | fixed: R3 says "as today" |
| N12 | Nit | fresh reader | Assumptions › 5 flags the trailer without the action | fixed: Assumptions point to task 3.3 |
| N13 | Nit | fresh reader | D5: "fetcher refused the URL" is odd for `timeout` | accepted: existing wording, unchanged by this plan |
| N14 | Nit | fresh reader | Hard sentences: Summary last line, D1 and D3 "Rejected", Assumptions › 1 | fixed: Summary, D1, D3, Assumptions reworded |
| N15 | Nit | fresh reader | Incident dated 2026-12-18 UTC, plan created 2026-12-17 | fixed: Why gives EST and UTC |
| N16 | Nit | fresh reader | "`detail` was already sent" stated three times | fixed: Why states it once |
| N17 | Nit | fresh reader | R3, R4, R5 each hold more than one rule | fixed: R4 split into R4 and R7, R5 one rule; contested for R3: no path or query is part of the format rule |
| N18 | Nit | fresh reader | R2: how wall-clock wait meets the monotonic deadline, and whether the margin counts | fixed: notes.md#d1 › Clocks |
| N19 | Nit | fresh reader | Methodology terms (`risk`, `triggers`, `apply`) unexplained | contested: frontmatter fields for the planning tool, not plan content |

## 2026-12-17 · design-review · whole plan · round 2 · passed
Reviewers: fresh reader ✅ · codebase fit ✅ · zoom out ✅ (zoom out read the saved round-2 codebase-fit report, so its agreement with N20, N22 and N29 is not independent; its N30–N32 are its own)

| ID | Sev | Lens | Finding | Resolution |
| --- | --- | --- | --- | --- |
| F11 | Major | fresh reader | Decision log empty while `design_review` says passed; round-1 outcomes not visible in plan.md | contested: the Decision log records changes after approval (plan template); review outcomes live here, now linked from plan.md › Links |
| N20 | Nit | codebase fit, zoom out | R8 claims every media-request refusal; one on a later piece crashes after headers (Non-goals) | fixed: R8 limited to refusals before streaming |
| N21 | Nit | codebase fit | Task 1.2 Verify cannot trigger the backend's only INFO record from a real fetch | fixed: task 1.2 Verify emits the records itself |
| N22 | Nit | codebase fit, zoom out | Subprocess logging from `LOG_LEVEL=DEBUG` turns on urllib3 logs with signed URLs (against D3) | fixed: D1, task 1.2, notes.md#d1 — only the `mx_fetcher_yt_dlp` logger |
| N23 | Nit | codebase fit | Task 2.2 copies `test_guard.py`, which never restores `connect_ex` | fixed: task 2.2 Verify restores `connect` and `connect_ex` |
| N24 | Nit | codebase fit | Phase preamble says 270a8a4 covers part of 2.5; it doesn't, nor 2.7's refused-address line | fixed: phase preamble |
| N25 | Nit | codebase fit, fresh reader | R5's fixed text misdescribes a bad scheme/credentials and a refused media host | fixed: R5 text names address or scheme; task 2.7 aligns the README row |
| N26 | Nit | codebase fit | Links: url-ingestion's rule is `media_unavailable`; the `refused_address` code is the README's | fixed: Links cite the README for `refused_address` |
| N27 | Nit | codebase fit | R4 "every failure": `_bad_request` replies bypass `_error` and are not logged | fixed: R4 limited to fetch failures |
| N28 | Nit | codebase fit | Phase `branch`/`base` null while task 3.3 uses `<base>` | contested: `/impl-plan start` sets `branch` and `base` |
| N29 | Nit | codebase fit, zoom out | Assumptions › 2: old fetcher's detail isn't always its code (deadline text, bad-request text) | fixed: Assumptions › 2 |
| N30 | Nit | zoom out | Risks › 1: a wrong `available_at` within the deadline sleeps up to 1800 s | fixed: Risks › 1 |
| N31 | Nit | zoom out | D6: classifying all `RequestError`s turns a non-guard handler bug from retried crash into a non-retried code | fixed: D6 |
| N32 | Nit | zoom out | Rollout: only the cpu worker runs `FetchClient`; say in-flight jobs survive (activity code only) | fixed: Rollout |
| N33 | Nit | fresh reader | Summary says "refusal of a redirect"; R8 covers any guard refusal | fixed: Summary |
| N34 | Nit | fresh reader | Summary's main risk and Assumptions' security reason differ | fixed: Assumptions › 1 |
| N35 | Nit | fresh reader | Summary omits that `timeout` is retried | accepted: Summary at its 12-line limit; D2 and Risks say it |
| N36 | Nit | fresh reader | Summary "adds R5 and R8" omits D1's logging and D4/D6 | fixed: Summary |
| N37 | Nit | fresh reader | `open`, `_request`, server/`_error`, fetcher modules, `FetchClient`, activity, core retry rules undefined | fixed: Terms › fetcher modules, FetchClient / fetch_media, core retry |
| N38 | Nit | fresh reader | R5's scenario asserts R4's log; R8's asserts the core's no-retry | fixed: Terms › core retry; R8 scenario reworded |
| N39 | Nit | fresh reader | R2 holds two rules (timeout, wait in detail) | contested: the wait in the detail is part of how it fails (as R3 in round 1) |
| N40 | Nit | fresh reader | R6 (cap) comes before R7 (detail in message) | accepted: order is cosmetic |
| N41 | Nit | fresh reader | D1 "the measurement" doesn't say which | fixed: D1 |
| N42 | Nit | fresh reader | Hard sentences: Summary "will keep", D4 "once R8 stops the crash", D6, D1 "Rejected", Assumptions › 2 | fixed: Summary, D1, D4, D6, Assumptions |
| N43 | Nit | fresh reader | "task 3.3" can't be located from plan.md | fixed: Assumptions |
| N44 | Nit | fresh reader | "Detail crosses the subprocess" has no decision behind it | accepted: mechanics in phase 01 task 2.3 |

## 2026-12-17 · approved · whole plan
Approved by the engineer after design review round 2 passed. Also approves phase 01, whose design review passed.

## 2026-12-17 · impl-review · phase 01 · round 1 · passed
Diff base: f189bae342867bcbd4f1c4e0f8376e6d9af5ed23 (diff = commit 2e8b050)
Reviewers: contract ✅ · failure ✅ · scope ✅

| ID | Sev | Lens | Finding | Resolution |
| --- | --- | --- | --- | --- |
| I1 | Nit | contract, failure, scope | R2/D2: the parent's kill timer starts at spawn, the backend's deadline after startup, so a wait ending in that ~1–2 s gap sleeps and dies as "fetch deadline exceeded" | accepted: the code is still `timeout` and retried; the gap matters only when extraction used nearly all of the 1800 s |
| I2 | Nit | contract, failure, scope | R4/D4: a non-request exception still crashes the subprocess, giving a 500 outside `_error` with no WARNING line | accepted: R4 covers failures the fetcher returns; uvicorn logs the traceback; D4's sentence is about the guard crash R8 removed (NaN case fixed as I21) |
| I3 | Nit | contract, failure, scope | R3/D3: tests use the same host for page and media, and never reach the request-URL fallback in `_http_detail` | fixed: test_backend.py MEDIA_URL on its own host + test_an_http_error_without_a_url_names_the_requested_host |
| I4 | Nit | contract | D5: no test for a detail equal to the code | fixed: test_fetch_media.py test_client_skips_a_detail_that_only_repeats_the_code |
| I5 | Nit | contract, scope | D1/1.2: no test that the wait is logged or that `_run` calls `_configure_logging` | fixed: test_backend.py wait-line assertion + test_server.py test_the_fetch_subprocess_sets_up_logging_first |
| I6 | Nit | failure | R8: the refused-media-host test calls `_request`, not `open` | fixed: test_server.py test_a_refused_media_host_is_refused_address now goes through `open` (HTML page with media on 127.0.0.2) |
| I7 | Nit | contract, failure | R4: an unknown code is logged after mapping to `unavailable` | fixed: server.py logs `exc.code`; test_server.py test_an_unknown_code_is_logged_as_sent |
| I8 | Nit | scope, failure | R5/D3: the fixed text keys on the code only; guard text under another code would now leave the fetcher (no such yt-dlp path found) | accepted: two reviewers checked yt-dlp's source; no path puts guard text in a message |
| I9 | Nit | contract, scope | R5–R8: no end-to-end test through the core's workflow or the guarded subprocess | accepted: the workflow passes the message unchanged; a guarded subprocess cannot reach the loopback test origin |
| I10 | Nit | contract | R5: a `check_host` refusal logs without the address | accepted: consistent with R5 (the detail names no address) |
| I11 | Nit | contract | D5/R7: a fetcher reply without a code (e.g. 401) now shows its detail to API clients | fixed: fetch_client.py adds detail only for known codes; test_fetch_media.py test_client_keeps_an_uncoded_reply_out_of_the_job |
| I12 | Nit | contract | D1: subprocess upper-cases `LOG_LEVEL`, the server doesn't | fixed: process.py parses LOG_LEVEL as the server; test_server.py test_the_subprocess_reads_log_level_as_the_server_does |
| I13 | Nit | contract | 2.2: `_request` duplicates `_classify`'s refused-address branch | fixed: backend.py `_request` relies on `_classify`; covered by the refused-media-host test |
| I14 | Nit | contract | 2.2: `refusing_guard` and `test_guard.py` hand-roll guard install; the latter still leaks `connect_ex` | fixed: tests/conftest.py installed_guard + autouse leak check (failed on the old test_guard.py) |
| I15 | Nit | contract | Three detail caps on one path (300 fetcher, 300 core, 2000 storage) | accepted: the caps live in separate projects |
| I16 | Nit | contract | 2.7: server module docstring still says `{"code": ...}` | fixed: server.py docstring |
| I17 | Nit | scope | R5/2.7: README row implies a redirect to a non-http scheme is `refused_address`; it is `unsupported_url` | fixed: README `refused_address` row |
| I18 | Nit | scope | R2: `{wait:.0f}s` can print "0s" | fixed: backend.py `{wait:.1f}s`; test_backend.py deadline test |
| I19 | Nit | scope | R3: `HTTP <status>` without a host when neither URL is known | accepted: yt-dlp's HTTPError always carries a URL, and the request URL is the tested fallback (I3) |
| I20 | Nit | failure, scope | 3.1/3.2: no evidence of the runs in the repository | fixed: evidence recorded below |
| I21 | Nit | failure | R4: a NaN `available_at` crashes `time.sleep` | fixed: backend.py `math.isfinite`; test_backend.py NaN case |

Evidence (I20):
- Task 3.1 (2026-12-17, before the round-1 fixes): core ruff, mypy src, pytest 213 passed; fetcher ruff, mypy src, pytest 80 passed, `mypy src tests` 7 errors (main: 13).
- Task 3.2 (2026-12-17 23:09–23:10 EST): fetcher and cpu-worker images rebuilt and restarted; job `23c47e5e277443c3883c7e69c45d1b65` for `https://www.youtube.com/watch?v=9VuKHN-Kkvg` went downloading → complete; fetcher log: `INFO:mx_fetcher_yt_dlp.backend:waiting 5.4s for the media to become available`, then `POST /v1/fetch` 200.
- After the round-1 fixes: core pytest 215 passed; fetcher pytest 85 passed, `mypy src tests` 7 errors; each fix's test fails with the fix reverted (I3, I4, I5, I6, I7, I11, I12, I18, I21; I14 by the leak check on the old test).

## 2026-12-17 · plan updated · phase 02 added
PR #8 review finding P1 (raw yt-dlp exception text, including redirect URLs, crossed the fetcher boundary into jobs) verified against yt-dlp 2026.12.12 and reproduced with a local redirect (notes.md#d7). The engineer asked for the remediation through the existing plan: R9, R10, D7, D8 and phase 02 added, the wrong Assumption struck, design review due again.

## 2026-12-17 · design-review · whole plan · round 3 · changes-requested
Reviewers: fresh reader ✅ · codebase fit ✅ · zoom out ✅ (round 3: phase 02 changed the design after approval; reports kept outside the plan folder until all three finished)

| ID | Sev | Lens | Finding | Resolution |
| --- | --- | --- | --- | --- |
| G1 | Major | codebase fit, zoom out | R10/D7/D8: phase 02 removes the last record of yt-dlp's reason for a non-HTTP failure (most YouTube refusals are `ExtractorError`), and Risks doesn't say so | fixed: D8 and R10 log yt-dlp's messages at DEBUG (engineer's choice); Risks, phase 02 Goal and tasks 2.2/2.3, notes.md#d8 |
| G2 | Major | zoom out | Rollout & rollback not updated: the image tag is overwritten so "previous images" is phase 01's leaky build; phase 01 must not ship alone; jobs failed since phase 01's local deploy may hold yt-dlp text; only the fetcher changes | fixed: Rollout & rollback rewritten (PR #8 carries both phases, rollback from `main`); Impact › Data records the 2026-12-18 job check (3 jobs, none with a detail) |
| G3 | Major | fresh reader | D6 vs D7/R9: unclear whether the guard's text counts as third-party; read literally, D7 removes the address from the log R5 relies on | fixed: D7 says the guard's text is the fetcher's own and stays the `refused_address` detail |
| G4 | Major | fresh reader | Frontmatter `status: implemented`, `approved` while phase 02 is draft and the review is due | fixed: plan `status: in-progress`; phase 02 awaits its own approval |
| G5 | Major | fresh reader | D6: which code a non-guard handler failure gets, and whether losing its retry is intended, is unstated | fixed: D6 names the fallback code and says it is not retried, by intent |
| G6 | Nit | all three | D7: which exception in the chain gives the type name | fixed: D7 and task 2.1 name the deepest exception in the chain |
| G7 | Nit | codebase fit | Task 2.1 puts `too_long` under `_classify`; it is raised in `open` | fixed: task 2.1 puts `too_long` in `YtDlpBackend.open` |
| G8 | Nit | codebase fit | Task 2.1 "a fixed phrase per code": only the two `msg[:300]` fallbacks change | fixed: task 2.1 changes only the two `msg[:300]` fallbacks |
| G9 | Nit | codebase fit, zoom out | Task 3.2 rebuilds the cpu worker, which phase 02 doesn't change | fixed: task 3.2 rebuilds the fetcher only; Rollout says phase 02 changes only the fetcher |
| G10 | Nit | zoom out | R9 scenario 1: the job already returns the submitted URL as `source.url`; only the error is protected | fixed: R9 scoped to the job error message; Non-goals note `source.url` |
| G11 | Nit | fresh reader | Summary: never says what R10 does; the refused_address claim is broader than R8; non-HTTP detail format missing | fixed: Summary names R10, the detail format, and "before streaming" |
| G12 | Nit | fresh reader | R9 "from its classification" doesn't fit R2's computed wait | fixed: R9 says "composed by the fetcher" |
| G13 | Nit | fresh reader | D8 links no evidence | fixed: D8 links notes.md#d8 |
| G14 | Nit | fresh reader | Assumption on `270a8a4` is historical; no base for phase 02 | fixed: the historical assumption removed; `/impl-plan start` sets phase 02's base |
| G15 | Nit | fresh reader | Rollout has no post-deploy check for R9/R10 | fixed: Rollout and task 3.2 add the made-up-token check |
| G16 | Nit | fresh reader | Readability: R8 phrasing, R9 scenario scope wording, D1 logging inside the sleep decision, D4 crash sentence, Risks bullet 1 length, main-risk mitigation stated three times | fixed for R9 scenario scope; accepted for the rest: wording only, no reader was misled |
| G17 | Nit | fresh reader | Terms: `unexpected_errors`, `FetchError`, request-validation replies, "PR #8"/"P1", D1's rounding | fixed for PR #8 (Summary introduces it); accepted for the rest: notes.md explains them |
| G18 | Nit | zoom out | Phase 02 Goal doesn't state the R10 trade-off | fixed: phase 02 Goal states the trade-off |

## 2026-12-18 · design-review · whole plan · round 4 · changes-requested
Reviewers: fresh reader ✅ · codebase fit ✅ · zoom out ✅ (all three lenses: the plan is `rigorous` with no review profile)

| ID | Sev | Lens | Finding | Resolution |
| --- | --- | --- | --- | --- |
| H1 | Major | fresh reader | D6/D7: `_classify`'s fallbacks never introduced; which of `unavailable`/`unsupported_url` applies when is unstated | fixed: D7 names the fallbacks and when each applies |
| H2 | Major | fresh reader | R9/D7: the full set of fetcher-written details is never listed, so R9 can't be checked | fixed: notes.md#d7 lists every detail; R9 links it |
| H3 | Major | fresh reader | What changes lists only phase 01 | fixed: What changes has the phase 02 bullet |
| H4 | Major | fresh reader (Nit: codebase fit, zoom out) | R10 "Below the DEBUG log level" says the reverse of the intent | fixed: R10 says "above DEBUG (INFO by default)" |
| H5 | Major | codebase fit | A failure after streaming starts escapes `_run`'s loop and prints a traceback at any level; a later piece's connection error carries urllib3's `Max retries exceeded with url: <path and query>`, putting signed media URLs in the container log; Risks calls such crashes bugs | fixed: R11, D9, Risks, notes.md#d9, phase 02 tasks 1.1 and 2.4 (engineer's choice) |
| H6 | Major | zoom out | Impact › Data's job check is one point in time while phase 01's leaky build still runs; nothing re-checks after the redeploy or says what to do with hits | fixed: Rollout and phase 02 task 3.2 re-run the stored-job check and cut hits back to the code |
| H7 | Nit | codebase fit | Task 1.1: base lowercases the leaked text, so an uppercase secret passes on base | fixed: task 1.1 uses lowercase secrets |
| H8 | Nit | codebase fit | R10/notes.md#d8: `deprecated_feature` writes to stderr even with a logger | contested: `deprecated_feature` uses `to_stderr`, which goes to the logger when one is set (YoutubeDL.py:1162-1165) |
| H9 | Nit | zoom out | D7 "deepest exception" has no tie-break when the walk branches | fixed: D7 and task 2.1 name the last exception the chain walk visits |
| H10 | Nit | fresh reader | R9 "failure log" undefined; Rollout's token check holds only at INFO | fixed: R9 names the WARNING lines; Rollout checks at INFO |
| H11 | Nit | fresh reader | Links: "which R8 restores" implies redirect refusals once worked | fixed: Links say R8 extends `refused_address` to redirects and media hosts |
| H12 | Nit | fresh reader | Summary: refusals also misclassified, not only crashed; after-streaming 403s still bare; phase 01 done | accepted: wording; the Summary is at its budget |
| H13 | Nit | fresh reader | Terms: transport error, handler failure, "finding P1", yt-dlp exception types, which process reads `LOG_LEVEL` | accepted: notes.md explains them |
| H14 | Nit | fresh reader | Readability: R5/R8/R10 scenarios add rules, D6/D7 sentences dense, Rollout and Assumptions restate facts, R9 scenario 3 vague | accepted: wording only |
| H15 | Nit | fresh reader | R7/D5: which attempt's detail a thrice-retried job keeps | fixed: D5 says a retried job keeps its last attempt's detail |

All Majors fixed (H1–H6), H8 contested, H12–H14 accepted; every reviewer completed, so `design_review` is passed for the plan and phase 02. Plan length stays 15 lines over its 250-line budget: phase 02 added R9–R11 and D7–D9; evidence is already in notes.md.

## 2026-12-18 · approved · phase 02
Gate `approve` passed after design review round 4.

## 2026-12-18 · started · phase 02
On `fix/7-available-at`, base 5e2cc8b (PR #8's head).

## 2026-12-18 · impl-review · phase 02 · round 1 · changes-requested
Diff base: 5e2cc8b (working tree). Reviewers: contract ✅ · failure ✅ · scope ✅

| ID | Sev | Lens | Finding | Resolution |
| --- | --- | --- | --- | --- |
| J1 | Major | contract, failure, scope | R11/D9: a body read error after streaming starts (reset, read timeout, short body) is not a `FetchError`, so it still prints a traceback and logs no code | fixed: `_read` in backend.py classifies body reads; test_server.py test_a_body_cut_short_while_streaming_is_logged_without_a_traceback (fails without it); D9 updated |
| J2 | Major | failure | R11/D1: under `python -m`, `process.logger` is `__main__`, so the new line bypasses the package handler (bare text via `logging.lastResort`); the test imports the module and can't see it | fixed: process.py names its logger `mx_fetcher_yt_dlp.process`; same test, run through the real `python -m` subprocess (fails without it) |
| J3 | Nit | failure | D1 (pre-existing): root has no handler in the subprocess, so urllib3 WARNINGs reach stderr via `lastResort`; `Failed to parse headers (url=…)` holds the full URL | contested: urllib3 gives its logger a `NullHandler`, so `lastResort` never fires; checked, and pinned by test_subprocess_logs_only_the_package_to_stderr |
| J4 | Nit | contract, failure, scope | R10 INFO test doesn't pin `LOG_LEVEL` | fixed: the R10 INFO test sets `LOG_LEVEL=INFO` |
| J5 | Nit | contract, failure, scope | README says detail never carries site text, but D3's host is the site's | fixed: README says detail never carries yt-dlp's or the site's message text and names only the host |
| J6 | Nit | contract, failure | `too_long`'s `:.0f` can print "600s exceeds" a 600 s limit | fixed: one decimal place; test_backend.py test_too_long_never_rounds_down_to_the_limit (fails without it) |
| J7 | Nit | contract, scope | D8/R10: a few yt-dlp writes bypass the logger (`parse_codecs` "Unknown codec", `warnings.warn`, `to_stdout`); fixed or codec text, no URLs | accepted: fixed or codec text, no URLs; recorded in notes.md#d8 |
| J8 | Nit | contract, failure, scope | The parent still logs uvicorn's traceback for its `RuntimeError`; untested through `fetch_process` | accepted: the parent's fixed `RuntimeError` text is unchanged by design (D9); now pinned through `fetch_process` by the J1 test |
| J9 | Nit | failure | `BrokenPipeError` on stdout prints a traceback when the server dies | accepted: only when the server process dies; no third-party text |
| J10 | Nit | contract | Two failure-log prefixes (`fetch failed:` and `fetch failed after streaming started:`) | accepted: both start `fetch failed`; the second says where |
| J11 | Nit | contract | `_open` test helper not reused by older tests | accepted: refactoring older tests is out of scope |
| J12 | Nit | failure | R9 scenario 1 checked at the backend only; R10/R11 tests use a plain `YoutubeDL`, not production options | accepted: scenario 2 covers the same path end to end; the J1 test runs production options |
| J13 | Nit | scope | `named` starts as the outer exception, so a chain without yt-dlp types names a non-yt-dlp type | accepted: only through `_classify`'s non-yt-dlp callers, which hit fixed phrases first; Decision log wording corrected |
| J14 | Nit | scope | Nested parentheses in the job error | accepted: cosmetic, well under the cap |
| J15 | Nit | contract, failure | plan.md Phases table shows 0/8 | fixed: Phases table |

All Majors fixed and pinned by tests that fail without them; every reviewer completed, so `impl_review` is passed.

## 2026-12-18 · impl-review · phase 02 · round 2 · changes-requested
Diff base: 5e2cc8b (working tree). Reviewers: contract ✅ · failure ✅ · scope ✅ (fresh reviewers; round 1's fixes included)

| ID | Sev | Lens | Finding | Resolution |
| --- | --- | --- | --- | --- |
| K1 | Major | failure, scope (Nit: contract) | R11/README: the parent's deadline always fires before the child's, so a deadline hit after streaming starts is killed with no `timeout` line, only the parent's `RuntimeError` | fixed: process.py `chunks()` logs `timeout (fetch deadline exceeded)` when it killed the stream; test_server.py test_a_deadline_after_streaming_starts_is_logged_as_timeout (fails without it); D9 updated |
| K2 | Nit | contract, failure, scope | J6 reopened: `.1f` still prints "600s exceeds" for 600.04 against 600 | fixed: `_seconds` rounds up to one decimal; test_backend.py test_too_long_never_rounds_down_to_the_limit now uses 600.04 (fails without it) |
| K3 | Nit | contract, scope | test_server.py's urllib3 comment contradicts J3 | fixed: comment says urllib3's NullHandler stops it and the test guards that |
| K4 | Nit | contract | README: "a redirect to another scheme is `unsupported_url`" holds for a page, not a media request (`unavailable`) | fixed: README row distinguishes a page redirect (`unsupported_url`) from a media redirect (`unavailable`) |
| K5 | Nit | contract | `_read` repeats `_request`'s catch-all wrapper; a programming bug in a read reads as `unavailable` | accepted: same wrapper as `_request`, both after the headers, where the core's view is fixed; the type name is still logged |
| K6 | Nit | contract | R9 scenario 3 and the job-error parts aren't tested end to end | accepted: the core copies `detail` unchanged (fetch_client.py); the live check covered the job |
| K7 | Nit | contract | Subprocess test setup repeated | accepted: test refactoring out of scope |
| K8 | Nit | contract | Logger names hard-code the package name | accepted: the explicit name is what keeps the line under the package handler (J2) |
| K9 | Nit | contract | notes.md#d9 line references stale | fixed: notes.md#d9 line references |
| K10 | Nit | failure | README "logs every failure" overclaims R4 (request-validation replies aren't logged) | fixed: README says every fetch failure and excludes request-validation replies |
| K11 | Nit | scope | R2: a wait ending between the two deadlines sleeps and is killed (phase 01's I1) | accepted: phase 01's I1, same gap; `timeout` and retried |

The Major fixed and pinned; every reviewer completed, so `impl_review` is passed. Round 2 is the last round.

## 2026-12-18 · done · phase 02
Gate `done` passed. Fetcher: 96 tests, ruff, format and `mypy src` clean, `mypy src tests` 7 (as on the base). Core: 215 tests, ruff, format and `mypy src` clean. Live on the rebuilt fetcher: the issue #7 link completed after `waiting 5.3s`; an unsupported URL with a made-up token failed as `unsupported_url: the site or its media is not supported (UnsupportedError)`, with the token in neither the job nor the fetcher log; no stored job error holds yt-dlp text. Reports for design rounds 3–4 and impl rounds 1–2 are in reviews/.

## 2026-12-18 · ADR review
ADRs in force reviewed: none (the repository had no ADR directory). Created: `docs/adrs/0001-fetcher-failure-details-are-written-by-the-fetcher.md`, from D3, D4, D7 and D8, confirmed by the engineer. The other decisions are tactical (the `available_at` wait, the timeout code, guard-error discovery, the core's message format). Plan closed after PR #8 merged.
