# Impl-review round 3 · failure & retry lens (fresh, blind)

Diff: `git -C /home/geo/develop/mx-transcription diff 7b50f16` (working tree).

I have read the contract (plan.md, the phase file, notes.md), the full diff's failure-relevant code, and the source of every reused helper the fetch activity depends on (`BoundedFileWriter`, `HeartbeatPacemaker`, `JobRepository.set_source`/`set_progress`/`mark`, `FilesystemArtifactStore.put_file`/`delete_prefix`, the workflow's `RetryPolicy`/heartbeat/cancellation config).

## Long-running unit under review

`fetch_media` (the only new long-running unit in the diff). Ordered awaits / side-effects, start → completion (including helpers):

1. `activity.info().attempt` — read attempt number (`cpu_activities.py:141`).
2. `self._job(req.job_id)` — **DB read; this snapshot `job` is the one reused for the superseded-object cleanup at step 12** (`cpu_activities.py:140`).
3. `BoundedFileWriter(...)` — creates a staging temp file `.upload-*.part` (`cpu_activities.py:143-147`, `files.py:91-92`).
4. `self.fetcher.stream(...)` enter — HTTP POST to the fetcher, read headers (`cpu_activities.py:149-155`, `fetch_client.py:96-107`).
5. duration check vs `max_media_duration_sec` — no durable effect (`cpu_activities.py:156-161`).
6. `jobs.set_progress(stage="downloading", 0.0)` — DB write #1, **unfenced** (`cpu_activities.py:162-164`).
7. chunk loop — `writer.write` (fs write + running SHA; raises `UploadTooLargeError`/`UploadRejectedError` → typed `media_too_large`/`media_invalid`) and periodic `set_progress(...)` — DB writes, **unfenced** (`cpu_activities.py:166-182`).
8. `check_filename(head.filename)` — pure (`cpu_activities.py:185-188`).
9. `writer.detach()` → close/fsync temp, `finally: writer.discard()` no-op (`cpu_activities.py:189,199-200`; `files.py:140-150`). Exiting the stream closes the httpx response.
10. `_commit_uninterruptible` (shield loop) → `_record_source` (`cpu_activities.py:206-220`).
11. `store.put_file(key, tmp)` — **durable object at `jobs/<id>/source/<attempt>`** via `os.replace` (temp consumed), DB untouched (`cpu_activities.py:231`; `filesystem.py:80-89`).
12. `jobs.set_source(attempt=...)` — DB write #2, **fenced** to `status IN active AND source_attempt <= attempt` (`cpu_activities.py:232-240`; `repositories.py:264-287`).
13. If lost: `store.delete_prefix(key)` (own object) and return (`cpu_activities.py:241-245`).
14. If won: `artifacts.put(kind="source", format=ext, …)` — DB write #3 (`cpu_activities.py:246-254`; `repositories.py:365-395`).
15. If won and `job.source_key` (the **step-2 snapshot**) `!= stored.key`: `delete_prefix(job.source_key)` (`cpu_activities.py:255-259`).

Key reused-helper behavior relied on, cited:
- `set_progress`/`mark` are guarded only by `only_if_active` (no attempt fence): `repositories.py:197-241`.
- `set_source` fence = active status AND `source_attempt IS NULL OR source_attempt <= attempt`; returns `bool(rowcount)`: `repositories.py:264-287`.
- `delete_prefix` is path-component based: file → `unlink`, else dir → `rmtree`, missing → 0 (no error): `filesystem.py:123-139`.
- `put_file` consumes the temp via `os.replace`: `filesystem.py:80-89`.
- `BoundedFileWriter.write` increments `size` *before* writing and raises on `size > max_bytes`, so at most the cap ever reaches the temp: `files.py:103-114`.
- `HeartbeatPacemaker._loop` catches only `Exception` (not `asyncio.CancelledError`) around `activity.heartbeat`, so a heartbeat/start-to-close timeout does **not** cancel the activity coroutine — the old attempt keeps streaming and can still run `set_progress`/the commit: `heartbeat.py:39-45`.
- Workflow fetch options: `heartbeat_timeout=60s`, `start_to_close = fetch_wall_timeout_sec + 120`, `FETCH_RETRY=3/2s`, `WAIT_CANCELLATION_COMPLETED` — `workflows.py:61-66,121-131`. `httpx.Timeout(timeout_sec, connect=10.0)` is a per-operation (read) timeout, so a slow-but-alive trickle keeps attempt N alive past `start_to_close`, producing the overlap (`fetch_client.py:74`).

## Findings

### F1 — Major — Superseded object survives when the winner's snapshot predates the lower attempt's commit
- Location: `src/mx_transcription/workers/cpu_activities.py:140` (snapshot) consumed at `:207 → :215 → :258-259`.
- Requirement/decision: D6 ("delete any `source/` objects an earlier attempt left"); task 4.3 verify "leaves no staging/orphan files"; contradicts the code's own comment at `:255-259`.
- Scenario: attempt 1 starts streaming slowly and reads its snapshot (`source_key=None`). A slow trickle keeps it alive past `start_to_close` (`fetch_client.py:74`), so Temporal starts attempt 2, which reads its snapshot at `:140` — still `source_key=None` because attempt 1 has not committed. Attempt 1 then finishes first and commits (`source_attempt=1`, `source_key=…/source/1`, artifact). Attempt 2 then commits: `set_source(attempt=2)` wins (`repositories.py:271` allows `1<=2`), row now `…/source/2`; but `:258` compares against attempt 2's **stale** snapshot (`None`), so it deletes nothing. Final state: DB correctly points at `source/2`, but the object `…/source/1` is orphaned in storage. Nothing reclaims it until the job is deleted (`transcriptions.py:793`); on a *completed* URL job the orphan (up to `max_upload_bytes`) persists.
- Evidence: cleanup reads the snapshot captured at `cpu_activities.py:140`, never the post-fence row; `sweep_stale_staging` only cleans `.staging/` (`filesystem.py:49-70`), not committed `source/<n>` objects.
- Extra blast radius: if the two attempts chose different containers, attempt 1's `kind="source"` artifact row is not removed (the winner's `artifacts.put` deletes only its own format: `repositories.py:379-382`), leaving two internal `kind="source"` rows, one pointing at the orphaned object.
- Exposing test: capture `job = await services.jobs.get(job_id)` **once** (before the first `_record_source`), call `_record_source(job, …, attempt=1)`, then `_record_source(job, …, attempt=2)` with that same pre-captured snapshot; today the source dir ends as `["1","2"]`, not `["2"]`. The existing M6 test (`:304-345`) passes a *fresh* `jobs.get` before each call (`:325,329,333`), which production never does, so it masks the bug.

### F2 — Major — An attempt that times out after `put_file` but before `set_source` leaves a committed object that nothing ever deletes
- Location: `cpu_activities.py:206-210` (`except BaseException: tmp.unlink… raise`) and `:231` (`put_file`) preceding `:232` (`set_source`); dropped step.
- Requirement/decision: D6; task 4.3 verify "leaves no … orphan files."
- Scenario: attempt 1 completes the stream, `put_file` lands `…/source/1` (durable), then the process is killed (SIGKILL/OOM) or `set_source` raises (transient DB error) before the row is written. Because the object was never recorded in the DB, every *later* attempt's cleanup (F1's stale `job.source_key`) cannot see it, and `sweep_stale_staging` only touches `.staging/` (`filesystem.py:49-70`). The old pre-refactor "delete any `source/` objects under the job prefix" step (notes.md#d6) was removed in the fence refactor and not replaced with a safe equivalent, so this window leaks a committed object on every timeout in that window (≤ once per attempt, 3 attempts).
- Wrong outcome: a URL job that ultimately *completes* can carry orphaned `…/source/<n>` files (multi-GB) with no DB reference; only manual job deletion (`transcriptions.py:793`) reclaims them.
- Exposing test: call `store.put_file(source_object_key(job,1), tmp)` directly, then run `fetch_media` at attempt 2 to completion; assert the source dir contains only `["2"]`. Today it is `["1","2"]`.

### F3 — Major — Zombie `set_progress` is unfenced and moves `stage`/`progress` backward across the downloading→preparing boundary
- Location: `cpu_activities.py:162-182` (`set_progress`), reaching `repositories.py:234-241` (`only_if_active` only, no attempt fence).
- Requirement/decision: D5 ("reported progress never moves backward"); plan Risk "A new stage confuses progress consumers."
- Scenario: attempt 1 is the slow zombie (trickle, alive past `start_to_close`); attempt 2 (faster, e.g. CDN cache hit) commits and the workflow marks `preparing/0.05` (`workflows.py:134-141`) and starts `prepare_media`/`transcribe`/`finalize` (job still `running`, so `only_if_active` passes). Attempt 1 keeps streaming and its periodic `set_progress(stage="downloading", progress≈0.0x)` (`:175-182`) flips the job's `stage` back to `downloading` and drops `progress` below 0.05 — progress moves backward and the stage regresses while the job is actually preparing/transcribing. It self-heals on the next forward mark, but every SSE/poll client in that window sees a backward transition.
- Evidence: the happy-path monotonic assertion is only `test_workflow.py:269-270`; no test forces a lingering lower attempt after a higher commit. `set_progress` has no `source_attempt`-style fence (`repositories.py:234-241`), unlike `set_source`.
- Exposing test: a workflow/fake-fetcher test where attempt 1 stalls long enough for a heartbeat/start-to-close retry to commit and advance the workflow, then attempt 1 emits a progress tick — assert `(stage,progress)` never returns to `downloading` after `preparing`. (Acceptable alternative fix: gate the activity's `set_progress` on `activity.info().attempt` matching the row's winning `source_attempt`, or skip progress writes once a higher attempt has committed.)

## Nits (one line each: location — what — why)

- N1 — `cpu_activities.py:207-220` + `workflows.py:130` — a cancellation landing *during* the uninterruptible commit is absorbed by the shield loop, so `fetch_media` returns success and the job ends `cancelled` with a committed source object+artifact+fields. Acceptable by design (D6 atomic commit; R10's scenario is mid-download, tested at `test_workflow.py:334-354`), but a "cancelled job with a committed source" state worth a comment.
- N2 — `migrations/versions/0003_source_attempt_fence.py` — adds a second new column `source_attempt` not named in the plan's Impact/Data section or Rollout ("the new column", singular); still nullable/forward-compatible and inert for old code, so harmless, but the plan text is now slightly inaccurate.
- N3 — `repositories.py:271` — the fence uses `<=` (equality would let a same-attempt re-`set_source` overwrite rather than fence). Currently unreachable (each attempt calls `set_source` once), so harmless; flagged for completeness.
- N4 — `test_fetch_media.py:202-222` `test_retry_with_a_newer_filename_leaves_no_orphan` — its name says "orphan" but it runs the *same* attempt twice (`ActivityEnvironment` default `attempt=1`), so it only proves same-key overwrite, not cross-attempt orphan safety; it gives false coverage for F1/F2.
- N5 — `cpu_activities.py:156` — the duration rejection fires before `set_progress`/any byte, but a fetcher connection was already opened and a staging temp created (removed in the `finally` at `:199-200`); no durable write, so R14 holds — noting only that the check ordering is "before commit" as required, not "before connect."
- N6 — two `TranscriptionWorkflow` runs cannot overlap for one job (`workflow_id = transcription-<job_id>`, `types.py:28-30`, deterministic; idempotent replay never starts a new workflow, `transcriptions.py:670-673`), so the "two runs overlapping" case is safe at the workflow level — recording as a checked non-finding.

Summary: F1 Major, F2 Major, F3 Major; six Nits. F1 and F2 are the direct answer to "can a superseded object survive?" — yes, through two paths (winner's stale snapshot in a concurrent commit, and an unrecorded object from a commit that died between `put_file` and `set_source`), and a completed job's next read/`prepare_media` correctly reads the *recorded* key (`cpu_activities.py:287-290` re-reads fresh), so transcription provenance stays correct — the defect is a persistent storage/artifact leak plus (in F3) a transient progress/stage regression, not wrong output.
