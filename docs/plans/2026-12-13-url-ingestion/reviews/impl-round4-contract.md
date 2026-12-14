# Impl-review round 4 · contract lens (fresh, blind)

Diff: `git -C /home/geo/develop/mx-transcription diff 7b50f16` (working tree; migration 0003 now tracked).

Method note: git/shell denied in sandbox; reviewed working tree on disk. No Blockers.

## source_attempt fence (as asked)
- Migration 0003 tracked; matches ORM (`add_column(... source_attempt Integer nullable)` vs `models.py`); chain 0001→0002→0003.
- Single-writer: yes (single `UPDATE … WHERE active AND (source_attempt IS NULL OR <= :attempt)`), equal-attempt re-write is intended retry convergence.
- Fenced on both source commit and progress: `set_source` self-fences; `set_progress(attempt=…)` routes through `_update(fence_attempt=…)`; `fetch_media` passes `attempt` at both progress sites. `mark_job` unfenced (correct).
- Full reclaim when higher wins: `for prior in range(1, attempt)` deletes every lower object; `delete_for`+`put` replaces the artifact row; loser deletes its own object; path-segment delete means `source/1` never matches `source/10`.
- Tests: repo-level fence + winner-side reclaim well tested; activity-level loser path + progress-fence wiring NOT (Major F1).

## Findings

### Major F1 — The fence's loser path and progress-fence wiring have no failing test
- Location: `cpu_activities.py:245–249` (`won=False` self-cleanup) and `:162–186` (`attempt=attempt` on both `set_progress` calls). Req: R7/R10/D6 fence.
- Failure scenario: if the `if not won:` guard were removed/inverted, a losing attempt would `delete_for`+`put` an artifact row at its own key and leave a stored `source/1` forever; if `attempt=` were dropped from the two `set_progress` calls a zombie could drag `stage/progress` back after the winner committed. No test runs `_record_source` at a lower attempt after a higher commit, and none asserts the fenced-progress wiring (all existing tests go winner-order 1→2 or hit the repository directly).
- Test that would expose it: commit attempt 2 via `_record_source`, then `_record_source(stale, …, attempt=1)`; assert row still `source/2`/`source_attempt=2`, artifact `[source_object_key(job_id, 2)]`, `source/1` absent. Plus an ActivityEnvironment test (attempt overridden) asserting a post-commit fenced progress write is dropped.

### Major F2 — Fetcher classifies transient pre-200 connection/timeout failures as permanent `unavailable`, violating D8/notes#d8
- Location: `fetchers/yt-dlp/src/mx_fetcher_yt_dlp/backend.py:34–48,75–79` (`_UNAVAILABLE_HINTS`, `_classify`), reached from `open()` `:184–195`. Req: R9, D8/notes#d8 ("reserve `unavailable` for definitive removal/privacy/geo; connection failures/timeout → retryable").
- Failure scenario: a public media host resets/stalls while yt-dlp extracts (pre-200) → `DownloadError("… Connection reset by peer")` → no unsupported/unavailable wording → `_classify` → `FetchError("unavailable")` → 404 → core non-retryable `media_unavailable`, job fails on first attempt with zero retries though transient. Only `timeout` site is `_stream` (post-200).
- Test that would expose it: fetcher test with a fake `YoutubeDL` raising `DownloadError("… The read timed out")` and `"Connection refused"`, asserting `FetchError.code == "timeout"`; today both yield `"unavailable"`.

## Nits (one line each)
- N1 `cpu_activities.py:136` — `HeartbeatPacemaker.update()` never called; heartbeat detail always empty; unobservable by tests.
- N2 `fetchers/.../server.py:72,151` — `create_app(timeout_sec=…)` dead; wall cap only in `_stream` (extract phase bounded by `socket_timeout=30` + core `start_to_close`).
- N3 `guard.py:84–85` — docstring overclaims subprocess (yt-dlp/FFmpeg) socket coverage; in-process guard can't see subprocess sockets; egress/`fetch` isolation is that backstop (D3/plan agree).
- N4 `transcriptions.py:295–308` vs `:359–373` — `url_fingerprint` duplicates `request_fingerprint` body; D4's "same canonicalization" is by copy; drift risk.
- N5 `repositories.py:289–308` vs `:205–216` — `set_source` re-implements `_update(fence_attempt=…)`'s predicate; two copies can drift.
- N6 `transcriptions.py:314–330` vs `guard.py:23–39` — refused-address predicate duplicated (R4 forces it); keep in step by hand.
- N7 `backend.py:145–159` — no test asserts hardening opts (`noplaylist`,`ignoreconfig`,`cachedir:False`, no cookies/external downloader); `_FakeYdl` records opts but never checks.
- N8 — repo has no CI; `alembic check` (0002/0003↔model parity) runs only under opt-in `-m postgres`; not continuously enforced.
- N9 — plan D6 literal "`put_file` at `source_key(job_id, filename)`" conflicts with the per-attempt key the code uses; the newer plan.md What-changes/Impact wording wins → stale text, not a code defect.
- N10 `storage/base.py:55–57` — `delete_prefix` protocol docstring ("key starts with prefix") contradicts the filesystem path-component semantics the reclaim correctness depends on (`source/1` must not match `source/11`); a future S3 store written to the docstring would delete the winner's own object.
- N11 `0002 downgrade` "refuse while URL jobs exist" is only the implicit NOT NULL violation, not explicit.

## Race judged acceptable (Nit)
- `cpu_activities.py:245–269` — artifact write is outside the fence: a lower attempt that won `set_source`, then was superseded mid-commit, could land its unfenced `delete_for`/`put` after the winner's, leaving the `source` artifact row pointing at the deleted `source/1`. Damage is a dangling bookkeeping row (job row stays correct; no API reads kind=source). Fenced artifact write would close it.

## Verdict
The `source_attempt` fence is real and the round-3 fixes hold (none came back). Contract falls short in two places: the fence's losing-attempt half is untested (F1), and the fetcher's error classification breaks D8's transient/permanent contract for pre-200 connection failures (F2). No Blockers.
