# Implementation review round 1 · failure and retry · 2026-12-19

Diff base: `4f64b4f5aef360dce586dd1a9c08650941ec5f91` (working tree, uncommitted changes included).

## Review report · phase 01 · failure lens

### Long-running units and their ordered awaits / side effects

1. **`submit_transcription` (upload)** — `transcriptions.py:501-625`
   - `before_file`: `parse_fields` (sync) → `jobs.get_by_idempotency_key` (read; `:521-525`) → if no job: `resolve_engine` (engine-config read) → `gate_submission` (config read, engine health/describe calls; `engines.py:127-163`). No persisted side effects.
   - `receive_upload` (`uploads.py:151-208`): streams body into a `.staging/.upload-*.part` file via `BoundedFileWriter`; `before_file` runs once after the file part headers arrive (`uploads.py:184-192`); on failure `writer.discard()` (`uploads.py:197-200`); on success `detach()` hands the staged path to the handler.
   - Handler `try/finally` (`transcriptions.py:544-563`): replay branch → fingerprint → `_replay` (sets 200/headers on `response`) → `_ensure_workflow_started(..., replay=True)`; new branch → fingerprint → `store.put_file` (`os.replace` staged file to `jobs/<id>/source/<name>`; `filesystem.py:86-95`); `finally` unlinks staged path.
   - `jobs.create` (`repositories.py:137-158`): single session commit inserting `queued` row.
   - `DuplicateIdempotencyKey` branch (`transcriptions.py:585-599`): `store.delete_prefix(job_prefix(loser_id))` → reload winner → `_replay` → `_ensure_workflow_started(replay=True)`.
   - `except BaseException` (`transcriptions.py:600-602`): `store.delete_prefix(job_prefix(job_id))`.
   - `artifacts.put` (`transcriptions.py:604-612`; `repositories.py:437-467`): source artifact row.
   - `_ensure_workflow_started(job, services, settings, replay=False)` (`transcriptions.py:657-688`): no pre-probe; `start_transcription`; on failure probe `workflow_status`; then `_StartRejected` → `jobs.delete` (`repositories.py:367-377`) + `store.delete_prefix` (`filesystem.py:129-148`) + `ApiError` 503 without Location; `_StartUnconfirmed` → 503 with Location (nothing deleted).
   - Set `Location`, return.

2. **`submit_transcription_from_url`** — `transcriptions.py:727-809`
   - Validation/normalization/parse (no side effects) → key lookup (`:759-765`) → replay: fingerprint (`parsed.engine or existing.engine`), `_replay`, `_ensure_url_started(replay=True)`; else `resolve_engine` + `gate_submission` → `jobs.create` → duplicate branch: reload winner, race fingerprint, `_replay`, `_ensure_url_started(replay=True)` → new: `_ensure_url_started(replay=False)` (`:691-698` maps both outcomes to 503+Location, keeps row).

3. **`_ensure_workflow_started`** — `transcriptions.py:657-688`
   - `job.status != "queued"` returns immediately (uses passed snapshot, no re-read).
   - `replay=True`: await `workflow_status`; non-`None` returns.
   - await `start_transcription(_workflow_input(job, settings))`.
   - `WorkflowStartRejected`: await `workflow_status`; non-`None` returns; probe exception logged; else warning + `_StartRejected`.
   - Other `Exception`: await `workflow_status`; non-`None` returns; probe exception logged; else warning + `_StartUnconfirmed`. (`asyncio.CancelledError` is BaseException, propagates without rollback.)

4. **`TemporalGateway.start_transcription`** — `services.py:85-97`
   - Await `client.start_workflow(...)`; `RPCError` with status in `DEFINITIVE_START_REJECTIONS` (`:51-60`) → `WorkflowStartRejected`; every other error re-raised. Verified in installed `temporalio/client/_impl.py`.

Helpers read and verified: `receive_upload`/`BoundedFileWriter` (`uploads.py`, `storage/files.py`), `FilesystemArtifactStore` (`filesystem.py`), `JobRepository`/`ArtifactRepository`/`reconcile_job` (`repositories.py`), Temporal `start_workflow` (`temporalio/client/_impl.py`), workers.

## Findings

#### 1. Major — Replay confirms a stale job snapshot; can start a workflow for a cancelled or failed job
- **Location:** `src/mx_transcription/api/transcriptions.py:521-525`, `:538-556`, `:657-688` (also `:759-764`, `:796-804`)
- **Requirement / decision:** R5, D1, D4 ("replay of a still-`queued` job"; `_ensure_workflow_started` guards only with `if job.status != "queued"`)
- **Failure scenario:** A keyed upload job exists `queued` with no workflow (e.g. after a 503 from an unconfirmed start). A retry streams a large file; `before_file` loads the `queued` row before streaming. While the file streams, another client cancels the job (`POST /{id}/cancel` with Temporal not knowing the workflow marks it `cancelled` at `transcriptions.py:862-863`), or a `GET` after the 60 s grace reconciles it to `failed`/`workflow_lost` (`repositories.py:592-601`). The handler continues with the pre-stream snapshot, `_replay` returns 200 with the stale `queued` body, and `_ensure_workflow_started` sees snapshot status `queued`, probes Temporal, finds no workflow, and starts a new workflow for the terminal job. The workflow's `mark_job` no-ops on terminal rows (`repositories.py:205-207`, `:232`), but `prepare_media`/`transcribe_audio`/`finalize_transcript` do not check status (`cpu_activities.py:146-150`, `:323-428`), so it runs FFmpeg and the engine and writes audio/artifact/segment rows for a cancelled or failed job (`artifacts.put` and `segments.replace` have no active guard, `repositories.py:384-394`, `:437-467`). The URL and race paths have the same TOCTOU on a narrower window between lookup and `workflow_status`.
- **Evidence:** lookup at `transcriptions.py:521-525` happens before `receive_upload` streams (`:538-543`); the handler never re-reads `accepted["existing"]` (`:546-555`); status is read only from the snapshot at `:665`.
- **Test that would expose it:** Submit keyed with `gateway.fail_start=True` → 503, row `queued`; then patch the module's `receive_upload` wrapper to call `services.jobs.mark(id, "cancelled", stage="done")` after the original returns; replay with the same key; assert `gateway.started` has no new entry (currently one entry with the cancelled job's id). A unit test calling `_ensure_workflow_started(stale_queued_record, ..., replay=True)` after marking the row cancelled gives the same failure.

#### 2. Major — Definitive-rejection rollback is two non-atomic writes and is never retried; partial failure leaves an orphan file or a permanently pinned key
- **Location:** `src/mx_transcription/api/transcriptions.py:613-620` (and `:552-555` replay mapping)
- **Requirement / decision:** R4 ("definitive rejection ... delete the job row and source files and answer 503"), D5
- **Failure scenario:**
  - *Death/failure after `jobs.delete` before `store.delete_prefix`:* row is gone, `jobs/<id>/source/<filename>` remains. Retry with the same key creates a fresh job id; an orphaned directory is never reclaimed because `reclaim_terminal_sources`/`source_attempt_objects` only consider numeric `source/<attempt>` upload-download objects (`filesystem.py:150-177`, `cpu_activities.py:295-305`), and uploads use non-numeric `source/<name>` (`keys.py:63-64`).
  - *`jobs.delete` raises (or the process dies before it):* the handler propagates a 500 leaving the row and source intact. A same-key retry then takes the replay branch, where `_StartRejected` is mapped to 503 + `Location` and the row is kept (`transcriptions.py:552-555`); the rollback R4 promised never happens. The job survives until `reconcile_job` marks it `failed`/`workflow_lost` after the grace, pinning its key (D5 dead-end).
  - A cancellation between the two awaits produces the same partial states.
- **Evidence:** `jobs.delete(job_id)` then `await services.store.delete_prefix(...)` with no recovery bookkeeping (`transcriptions.py:615-617`); no code path deletes a kept replay again.
- **Test that would expose it:** With `gateway.reject_start=True`, monkeypatch `services.jobs.delete` to raise once; assert the response is the documented 503 and a same-key retry completes the rollback or returns consistent state. Currently DB error escapes as 500 with the job kept, and after-row-delete leaves an orphan file.

#### 3. Nit — Cancellation/exception after `jobs.create` commits deletes the source file but leaves the row pointing at it
- **Location:** `transcriptions.py:565-602` (pre-existing ordering, adjacent to changed path)
- **What / why:** If `jobs.create` commits and the await is then cancelled (or `JobRecord.model_validate` raises), sibling `except BaseException` deletes `job_prefix(job_id)` while committed row keeps `source_key`; replay starts workflow, which fails `prepare_media`, losing media. Test: wrap `jobs.create` real then raise `asyncio.CancelledError`.

#### 4. Nit — Crash between `store.put_file` and `jobs.create` leaves an unreclaimed upload source object
- **Location:** `transcriptions.py:559-566` (pre-existing ordering)
- **What / why:** `os.replace` lands `jobs/<new_id>/source/<name>` before any row; process death leaves file no sweep/reclaim handles because `source_attempt_objects` ignores upload filenames (`filesystem.py:150-177`).

#### 5. Nit — Race loser can surface an unhandled `DuplicateIdempotencyKey` (HTTP 500) when the winner rolls back concurrently
- **Location:** `transcriptions.py:585-590`, `:796-800`
- **What / why:** If winner's definitive-rejection rollback deletes its row between loser's failed insert and `get_by_idempotency_key`, `existing is None` re-raises raw exception (no handler → 500); pre-existing race, adjacent to accepted race risk.

#### 6. Nit — Failed-start warnings lose traceback and probe-confirmed start failures log nothing
- **Location:** `transcriptions.py:679`, `:687` (and `:671-674`, `:681-684`)
- **What / why:** Task 3.3 says old `logger.exception` was only server-side trace and "must not be lost"; new `logger.warning("... %s", exc)` omits `exc_info` and exception type; a start that throws but whose probe finds the workflow returns with no log at all.

#### 7. Nit — Docs over-generalize definitive rejection for URL submissions
- **Location:** `docs/architecture.md:87` vs `transcriptions.py:691-698`
- **What / why:** "A definitive Temporal rejection removes the row and files (503)" is only the upload path; a URL new submission whose start is definitively rejected keeps the row and answers 503 + `Location`; the sentence before the `from-url` clause doesn't distinguish.

#### 8. Nit — Upload docs omit the `workflow_lost` pinned-key caveat that D5 says uploads inherit
- **Location:** `docs/api.md:52-54`
- **What / why:** A kept upload job failed by `reconcile_job` pins its key exactly like URL job, but upload section only says "Retry with the same key".

#### 9. Nit — D3 classification seam has no direct test, and fake does not model `WorkflowAlreadyStartedError`
- **Location:** `src/mx_transcription/api/services.py:51-60`, `:85-97`; `tests/fakes/workflows.py:20-26`
- **What / why:** All tests use `RecordingGateway.reject_start`/`fail_start`; no test constructs `RPCError` statuses to pin definitive vs passthrough (especially `ALREADY_EXISTS` as `WorkflowAlreadyStartedError` from SDK), so a change to the set or classification would pass suite.
