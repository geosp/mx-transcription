# Implementation review round 2 · failure and retry · 2026-12-19

Diff base: `4f64b4f5aef360dce586dd1a9c08650941ec5f91` (working tree, uncommitted changes included).

## Failure and retry lens

No Blocker findings. I4 (two-step rollback) not re-raised.

### Long-running units and ordered awaits / side effects

1. **`submit_transcription` (upload)** — `transcriptions.py:501-629`
   - `before_file` (`:519-536`): parse fields → key lookup (read-only) → if absent resolve engine + gate. No persisted side effect.
   - `receive_upload` (`uploads.py:151-208`): streams to `.staging/.upload-*.part`; `before_file` once when file part starts (`:184-192`); failure discards writer (`:197-200`); success detaches.
   - Handler `try/finally` (`:544-567`): replay refresh row by id (`:549`) → 404 if deleted → fingerprint stored engine → `_replay` → `_ensure_started_with_location`; fresh path fingerprint → `store.put_file` (`os.replace`); `finally` unlinks staging.
   - `jobs.create` (`:570-588`, one transaction); `DuplicateIdempotencyKey` branch (`:589-603`) deletes loser prefix (`:590`), re-looks up key, race fingerprint, `_replay`, confirm; `except BaseException` (`:604-606`) deletes loser prefix on create failure.
   - `artifacts.put` (`:608-616`, separate transaction).
   - `_ensure_workflow_started(replay=False)` (`:617-618`); `_StartRejected` deletes row then prefix and 503 without `Location` (`:619-624`); `_StartUnconfirmed` 503 + `Location` (`:625-626`).
   - Set `Location`, return (`:627-629`).

2. **`submit_transcription_from_url`** — `transcriptions.py:776-858`
   - Validation/normalization/parse → key lookup (`:808-814`) → replay fingerprint stored engine → `_replay` → `_ensure_url_started(replay=True)`; fresh resolve engine/fingerprint/gate (`:815-824`) → `jobs.create`; duplicate branch reload/deleted check/race fingerprint/replay/confirm; fresh `_ensure_url_started(replay=False)` (both outcomes map to 503+Location, row kept) → set `Location`, return.

3. **`_ensure_workflow_started`** — `transcriptions.py:661-731`
   - `latest = await jobs.get(job.id)` (`:669`); return if `None` or non-`queued` (`:670-671`).
   - `replay=True`: await `workflow_status` (`:675`); non-`None` returns; probe exception → WARNING + `_StartUnconfirmed` (`:677-684`).
   - Await `start_transcription(_workflow_input(job, settings))` (`:686`).
   - `WorkflowStartRejected`: probe (`:689`); non-`None` warns + returns; probe exception warns and falls through; warn classification + job id, raise `_StartRejected` (`:690-710`).
   - Other `Exception`: probe (`:713`); non-`None` warns + returns; probe exception warns and falls through; warn + raise `_StartUnconfirmed` (`:714-731`).
   - `asyncio.CancelledError` is `BaseException`, bypasses both `except Exception` blocks.

4. **`TemporalGateway.start_transcription`** — `services.py:85-97`
   - Single await `client.start_workflow(..., id=transcription_workflow_id(job.job_id), id_reuse_policy=REJECT_DUPLICATE)`. SDK turns `ALREADY_EXISTS` into `WorkflowAlreadyStartedError` (not `RPCError`), so it propagates uncertain and is probed. Tested in `tests/test_services.py`.

### Failure-point coverage
- **Before first save:** staging discarded on failure; boot sweep for hard kill; `store.put_file` before `create` is only partial state (Nit 6).
- **After last save before completion:** queued row with source and no workflow; keyed retry starts it; keyless duplicate left for `reconcile_job`; death after successful start before 202 → keyed retry probes/returns 200; keyless no Location inherent.
- **Partly applied write:** ambiguous create commit (Nit 5), `artifacts.put` failure (Nit 3), rollback (I4).
- **Prior state under same key/id:** kept queued job; replay refreshes row and helper re-reads; failed `workflow_lost` pins key (documented); closed workflow found by probe leaves queued job to `reconcile_job` (Nit 9).
- **Cancellation:** staging discard; `CancelledError` mid-start/probe leaves queued row/source (Nit 4); cancel during replay probe still allows a start (Major 1).
- **Overlapping runs:** two replays probe absent → one wins, other gets WorkflowAlreadyStartedError/RuntimeError → probe finds it; race winner/loser overlaps (Nits 7, 8, decided race risk); replay vs cancel/reconcile (Major 1).

### Findings

#### 1. Major — Residual cancel/reconcile window between the helper's row re-read and the start still starts a workflow for a cancelled or failed job
- **Location:** `src/mx_transcription/api/transcriptions.py:669-686` (re-read `:669`, replay pre-probe await `:675`, start `:686`); cancel handler `:900-913`
- **Requirement / decision:** R5, D4, Decision log 2026-12-19
- **Failure scenario:** A keyed upload job K is `queued` after an earlier 503. A same-key replay arrives; helper reads `latest` as `queued` (`:669`) and (replay=True) awaits `workflow_status` (`:675`), which can hang on a slow/partly-dead Temporal (notes §D4). While it hangs, another client calls `POST /{id}/cancel`: `request_cancel`, `workflows.cancel` returns False (workflow not yet existing), and `jobs.mark(id, "cancelled", stage="done")` runs (`:904-912`). The probe then returns `None`; helper uses already-loaded `latest` and calls `start_transcription` (`:686`), starting a workflow for the now-cancelled job. Cancel already returned; nothing cancels the new workflow. Its `mark_job` no-ops on terminal rows (`repositories.py:205-207`, `:232`), but `prepare_media` does not check status (`cpu_activities.py:146-150`, `:323-391`) and runs FFprobe/FFmpeg; it writes a normalized FLAC and audio artifact before `transcribe_audio` rejects the terminal job (`stt_activities.py:97-101`). Same outcome if `reconcile_job` fails a kept job older than the 60 s grace during the probe (`repositories.py:594-601`). The re-read fixed I3's streaming-window case; this is the same wrong outcome in the narrower probe/start window.
- **Evidence:** `latest = await services.jobs.get(job.id)` at `:669` is the only status check; `:670-671` returns only for non-queued/none; following awaits (`:675`, `:686`) do not re-check the row.
- **Test that would expose it:** Keyed submit with `gateway.fail_start=True` → 503, row `queued`; replay same key while monkeypatching `gateway.workflow_status` so its first call marks the job `cancelled` (`services.jobs.mark(id, "cancelled", stage="done")`) and returns None; assert `gateway.started == []` and row remains `cancelled`. Currently one start is recorded for the cancelled job.

### Nits

- `transcriptions.py:549-560, 592-598, 808-814` — the 200 replay body is built from the refresh/lookup snapshot before `_ensure_workflow_started` re-reads (`:669-671`); a cancel/reconcile/delete landing after that refresh yields 200 body still saying `queued` (or 200 for row deleted after refresh, not the 404 the Decision log promises), because helper's `latest is None`/non-queued path returns silently rather than updating/rejecting response.
- `transcriptions.py:669, 549, 592` — transient DB error in newly added `jobs.get` re-read/refresh escapes as unhandled 500 with no `Location` after row and source persisted; keyed retry recovers once DB returns; keyless gets no Location and retry creates second job, first left for pull-only `reconcile_job`.
- `transcriptions.py:608-616` — `artifacts.put` is a third transaction between `jobs.create` and start, outside start mapping; its failure returns 500 without `Location` leaving queued row and stored source with no source artifact row and no workflow (pre-existing ordering; keyed retry starts workflow but never rewrites artifact row).
- `transcriptions.py:686, 675, 689, 713` — `asyncio.CancelledError` is `BaseException`, so cancellation during start/probe bypasses `except Exception`, logs no classification and returns no `Location`; same-key retry recovers; keyless upload is orphaned to pull-only `reconcile_job` (acceptable: keeping row/source is safe choice).
- `transcriptions.py:604-606` (pre-existing) — `except BaseException` deletes `job_prefix` when `jobs.create` raises after an ambiguous commit or cancellation lands after commit, leaving committed row pointing at deleted `source_key`; replay workflow fails in `prepare_media`. Test: wrap `jobs.create` to commit then raise.
- `transcriptions.py:563-570` (pre-existing) — `store.put_file` lands upload source before any row; death between leaves source object no sweep/reclaim handles because `source_attempt_objects` matches only numeric attempt names (`filesystem.py:150-177`, `keys.py:63-75`).
- `transcriptions.py:592-594, 847-849` (pre-existing) — race winner's rollback deleting row between loser's failed insert and loser's key re-read causes `existing is None: raise` raw `DuplicateIdempotencyKey` (HTTP 500 no envelope) instead of clean retryable response.
- `transcriptions.py:590` — race loser's `store.delete_prefix` before winner replay; storage fault turns valid race replay into 500 and leaves loser orphan source object (same operational class as I4).
- `transcriptions.py:689, 713` (and pre-probe `675`) — any non-`None` status counts as "start landed", including a closed/failed/cancelled workflow for a still-queued job; response 200/202 and job waits for pull-only `reconcile_job` (accepted per plan Risks bullet 2 for replays within Temporal retention).
- `transcriptions.py:678-684` — replay pre-probe failure logged as "workflow start unconfirmed … status probe failed" though no start was attempted; outcome mapping is correct.
- `docs/architecture.md:87` — "For an upload, a definitive Temporal rejection removes the row and files (503)" omits that an upload replay under definitive rejection keeps the row and answers 503 with `Location`; route description at `transcriptions.py:483` correctly says "of a new submission".
- `transcriptions.py:791-794` — URL replay still checks `url_ingestion_ready` before key lookup, so a same-key retry of an accepted URL job returns 409 `ingestion_disabled` if fetcher later disabled; pre-existing, outside R1's upload scope.
