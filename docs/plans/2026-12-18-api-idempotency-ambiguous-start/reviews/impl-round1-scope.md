# Implementation review round 1 · scope and composition · 2026-12-19

Diff base: `4f64b4f5aef360dce586dd1a9c08650941ec5f91` (working tree, uncommitted changes included).

## Scope review — phase 01

### Major

**1. Replay uses the pre-stream `existing` snapshot for the response and the start decision**
- **Location:** `src/mx_transcription/api/transcriptions.py:521-525, 546-555`
- **Requirement / decision:** R5, D5, Risks (kept-job dead-end)
- **Failure scenario:** Key `K` is a kept `queued` job whose workflow is absent and whose 60 s reconcile grace has elapsed. A keyed retry starts a slow upload. `before_file` fetches `existing` with `status == "queued"` before streaming. While the file streams, a concurrent `GET`/SSE runs `reconcile_job` and marks the job `failed` (`workflow_lost`). When the upload finishes, `_replay(existing, ...)` returns a stale 200 body with `status: "queued"`, and `_ensure_workflow_started(existing, ..., replay=True)` sees the snapshot's `queued` status, probes `workflow_status` → `None`, and calls `start_transcription` for the failed job.
- **Evidence:** Plan D5: "after `reconcile_job` fails a kept job (`workflow_lost`), a same-key retry returns the failed job and a new key is needed"; code snapshots `existing` in `before_file` and reuses it after the full upload stream without re-reading the row.
- **Test that would expose it:** Submit a keyed job with `fail_start=True` (kept `queued`), make the grace elapse, then perform a keyed retry while triggering `reconcile_job` after `before_file`/during streaming. Expect a 200 replay of the failed job and no new start; the current code returns stale `queued` and records a start. Also test a job deleted between `before_file` and handler completion.

**2. D3 rejection classification and R6 duplicate-start protection are never exercised through `TemporalGateway`**
- **Location:** `src/mx_transcription/api/services.py:51-97`; `tests/fakes/workflows.py:20-26`; `tests/test_api.py:389, 404, 436`
- **Requirement / decision:** D3, R4, R6
- **Failure scenario:** All route tests use `RecordingGateway.reject_start` or monkeypatch `start_transcription` to raise `WorkflowStartRejected` directly, bypassing `TemporalGateway.start_transcription`'s RPC-status classification. If `DEFINITIVE_START_REJECTIONS` is edited to include an uncertain status such as `ALREADY_EXISTS` or omits one of D3's five statuses, every current test still passes, yet new uploads would either rollback on an uncertain start (deleting live jobs) or keep jobs on definitive rejections. Likewise, no test exercises a real duplicate workflow ID: the SDK raises `WorkflowAlreadyStartedError` (not `RPCError`), and the fake does not enforce deterministic IDs or `REJECT_DUPLICATE`. The R6 claim that a second start becomes a rejection the probe confirms is only assumed.
- **Test that would expose it:** Unit-test `TemporalGateway.start_transcription` with a fake client raising `RPCError` for each status in D3 plus `UNKNOWN`/`INTERNAL`, asserting `WorkflowStartRejected` only for the definitive set and unchanged propagation otherwise; also raise `WorkflowAlreadyStartedError` / enforce workflow-ID uniqueness and assert one workflow and probe-confirmed success. Additionally, a test against the real Temporal dev server (`tests/test_workflow.py`) starting the same workflow ID twice with `REJECT_DUPLICATE` and asserting `WorkflowAlreadyStartedError` would observe the R6 mechanism end to end.

### Major

**3. D2 stored-engine fingerprinting is untested on the URL path and on both race-path sites**
- **Location:** `src/mx_transcription/api/transcriptions.py:759-766, 791-802` (and upload race path `591-593`); tests only `tests/test_api.py:300-322`
- **Requirement / decision:** R2, D2
- **Failure scenario:** D2 explicitly promises "Both paths get this, at every replay and race-path fingerprint site." If the URL replay or URL race fingerprinting regresses to using the re-resolved default instead of `parsed.engine or existing.engine` (or upload race regresses to using the pre-stream resolved `engine`), all existing tests still pass because default engines do not drift in those tests. After a default-engine change, an identical keyed URL retry becomes `409 idempotency_conflict` (the M1 half) or a race loser with an omitted engine is rejected; explicit-engine conflict behavior on URL replay is also unpinned.
- **Test that would expose it:** Add URL tests mirroring R2: submit URL with key and no engine, update `engine_config.default_engine` via `EngineConfigRepository.update`, identical retry → 200 replay, explicit different engine → 409; add URL race-path test with `get_by_idempotency_key` stubbed to miss until create.

**4. R1's "fresh keyed request still hits the engine gate" condition has no test**
- **Location:** `src/mx_transcription/api/transcriptions.py:521-535`
- **Requirement / decision:** R1 (second bullet), D1
- **Failure scenario:** Existing gate tests (`test_submission_validation`, `test_engine_disabled_and_unavailable`) are all keyless. New replay tests all have an existing job. If `before_file` were changed to skip `resolve_engine`/`gate_submission` whenever an `Idempotency-Key` header is present—rather than only when a job exists—every test would still pass, while a fresh keyed submission on an unavailable engine would bypass the gate (or create a job) instead of returning `503 engine_unavailable` / `422` / `409`.
- **Test that would expose it:** Keyed submission with a fresh key and `fake_engine.down = True` → 503 `engine_unavailable`, zero jobs, zero starts; fresh key + unknown engine → 422 `validation_error`; fresh key + disabled engine → 409 `engine_disabled`.

**5. D4 matrix branches for definitive-rejection replays and probe-failed rollback are untested**
- **Location:** `src/mx_transcription/api/transcriptions.py:552-556, 595-599, 671-688`
- **Requirement / decision:** R5 ("a replay ... must never delete"), D4 safety matrix
- **Failure scenario:** Replay tests only exercise uncertainty via `fail_start`/`unreachable`; none uses `reject_start=True`. If the replay branches mapped `_StartRejected` to the rollback path or only caught `_StartUnconfirmed`, current tests would still pass, but a replay whose start is definitively rejected would delete the job/source or return a 500 instead of keeping them with `503` + `Location`. Similarly, the D4 row `rejected | absent or probe failed` for a new upload (rollback on probe failure) is unverified.
- **Test that would expose it:** Submit keyed job, make workflow status absent, set `gateway.reject_start = True`, replay → `503` with `Location`, row and source still present; repeat with `gateway.unreachable = True` (probe fails) → same, nothing deleted. For new upload with `reject_start=True` and `unreachable=True`, assert `503` without `Location` and row/files removed.

### Nits

- `src/mx_transcription/api/transcriptions.py:667-688`: replay pre-check runs inside the start `try`, so a pre-check failure counts as a start failure and triggers another `workflow_status` attempt, doubling the probe deadline per replay while logging an unconfirmed start. A separate handler for the pre-check would avoid the duplicate probe and mislog.
- `src/mx_transcription/api/transcriptions.py:675-687`: recovered start failures (lost acknowledgement or rejection whose probe finds the workflow) return before any warning, and the warnings omit the traceback that the removed `logger.exception` emitted, so the server-side trace of those start exceptions is lost.
- `docs/api.md:52-54` and table line 29: upload retry advice omits the `workflow_lost` pinned-key dead-end qualification present in the URL section at line 72, even though uploads inherit that dead-end per D5/Risks.
- `docs/api.md:29`: "retry with the same key" for a 503 with `Location` is incomplete for keyless clients, which cannot reuse a key and can only poll `Location` (the plan's Assumptions acknowledge keyless parity; the table omits the fallback).
- `tests/fakes/workflows.py:20-26`: the fake lacks deterministic workflow-ID/`REJECT_DUPLICATE` semantics and records a start even when the ID already exists; `test_replay_starts_missing_workflow` therefore asserts `[job_id, job_id]` and cannot distinguish one workflow from two genuine starts.
- `tests/test_api.py:436-472`: race-path test covers only the "winner workflow absent → start" branch, not R5's fourth-bullet "winner workflow running → no second start" branch.
- `tests/test_api.py:389-401`: definitive-rejection rollback test is keyless; it does not assert a keyed rollback frees the key (row gone so a new submission can reuse it) or returns keyed 503 without `Location`.
- `tests/test_api.py:404-421`: rejection-with-workflow-present asserts row kept but not stored source file remains.
- `tests/test_api.py:300-322, 423-433`: no test starts a missing workflow on replay after default drift, so D6's stored-row `_workflow_input` is not asserted at replay-start scope.

### Nits

- `src/mx_transcription/api/transcriptions.py:668-688`: replay pre-probe inside the same `try` as the start call; a pre-probe exception triggers a second `workflow_status` call and logs "start unconfirmed" even though no start was attempted (doubling probe deadline).
- `src/mx_transcription/api/transcriptions.py:671-688`: recovered start failures return before any warning; warnings omit traceback that removed `logger.exception` emitted.
- `docs/api.md:52-54`, `:29`: upload retry advice omits `workflow_lost` pinned-key dead-end; table's "retry with the same key" lacks the keyless `Location` polling fallback.
- `tests/fakes/workflows.py:20-26`: fake lacks deterministic workflow-ID/`REJECT_DUPLICATE` semantics.
- `tests/test_api.py:436-472`: race-path test covers only absent→start branch, not running→no-second-start.
- `tests/test_api.py:389-401`: definitive-rejection rollback test keyless; does not assert keyed rollback frees key or keyed 503 without `Location`.
- `tests/test_api.py:404-421`: rejection-with-workflow-present does not assert source file remains.
- `tests/test_api.py:300-322, 423-433`: no drift test for replay-start / D6 stored-row input fields.

**Note:** Much of the evidence for findings 2, 3, 4, and 5 is anchored to specific tests that should fail under a regression; the preceding brief is the full report from the scope lens.
