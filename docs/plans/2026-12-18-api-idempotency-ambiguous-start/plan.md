---
title: Make submission retries safe when an engine or Temporal is unavailable
status: implemented
created: 2026-12-18
updated: 2026-12-19
risk: rigorous
triggers: [public-contract, persistence, concurrency, distributed-side-effects]
design_review: { status: passed, rounds: 2, last: 2026-12-18 }
approved: 2026-12-18
adr_review: null
---

# Make submission retries safe when an engine or Temporal is unavailable

## Summary

Issue #10's P1 section reports two upload defects, both revalidated on `main`. M1: the engine
is gated before the Idempotency-Key lookup, so a retry of an accepted request can fail
503/422/409 though the job exists. M2: any workflow-start exception deletes the job row and
source files, though the start may have landed anyway.

The upload handler looks the key up before gating and fingerprints replays against the stored
engine. One shared start-confirmation helper serves both submission paths and distinguishes
confirmed workflow existence, confirmed rejection and unresolved outcomes; every failed start
keeps the job row and source media and answers 503 with `Location` — **BREAKING** for the
documented "nothing was stored" upload contract. Upload replays also start a missing workflow.
Workers refuse a running-state transition for terminal, deleted or cancellation-requested jobs
and stop before media processing, closing the late-start cancellation race.

Main risk: kept jobs outliving their usefulness until `reconcile_job` settles them (Risks).

## Why

- M1 — `before_file` gates the engine before the Idempotency-Key lookup, so while the engine is down or the default changed a keyed retry of an accepted request answers 503/422/409. The URL path looks up first but still fingerprints against the fresh default. Details: notes.md#evidence
- M2 — the upload path deletes the job row and every stored file on any start exception; the workflow may be running after a lost reply, deleting orphans it and destroys media the client never got a 202 for. The URL path already keeps the row and answers 503 + `Location`. Details: notes.md#evidence
- Baseline: clean tree, `main` == `origin/main` (4f64b4f), `uv run pytest -q` → 215 passed, 6 deselected.

## What changes

- The upload handler looks up the Idempotency-Key inside `before_file` before the engine gate; replays fingerprint against the stored engine (R1, R2, D1, D2).
- One `_ensure_workflow_started` helper classifies confirmed rejection, confirmed workflow existence and unresolved outcomes, probing before concluding; a failed probe is never absence (D3, D4).
- `TemporalGateway.start_transcription` raises `WorkflowStartRejected` only for RPC statuses guaranteeing nothing was scheduled (D3).
- Every failed start keeps the job row and source media and answers 503 with `Location` — **BREAKING** for the documented "nothing was stored" upload contract; no failed start deletes state (D5, D7).
- Upload replays (normal and insert-race) confirm workflow state and never delete; workflow inputs come from the stored row via one builder (R5, D6).
- Workers refuse a running-state transition for terminal, deleted or `cancel_requested` jobs and stop before the next activity, so a late workflow start performs no media work (R7, D8).
- Docs: module docstring, route descriptions, `docs/api.md`, `docs/architecture.md`, regenerated `docs/openapi.json`.

### Non-goals

- Issue #10's other findings (persistence and P2 items); this plan covers the P1 section only and does not close the master issue.
- Changes to `reconcile_job`'s grace period or failure semantics — the safety net as it stands.
- Worker, workflow or Temporal deployment changes beyond refusing inactive running transitions.
- Destructive rollback for failed starts or distributed coordination across PostgreSQL and Temporal.

## Terms

- **Idempotency-Key**: client-chosen header that makes a submission retryable; the same key with the same request returns the original job.
- **Replay**: answering a repeated request with the original job — normally 200 with `Idempotent-Replayed: true`; 503 with `Location` when workflow state is unconfirmed.
- **Insert-race path**: the `DuplicateIdempotencyKey` branch where two submissions raced on one fresh key; the loser confirms the winner's job (R5).
- **Deterministic workflow ID**: derived from the job ID (`transcription_workflow_id`); `REJECT_DUPLICATE` refuses a second start for one job.
- **Fingerprint**: sha256 of the canonical request; a mismatch under a known key is 409 `idempotency_conflict`.
- **Engine gate**: `resolve_engine` plus `gate_submission`'s live checks — 422 unknown, 409 disabled, 503 unreachable.
- **Definitive rejection**: a Temporal RPC status guaranteeing the workflow was never scheduled (D3).
- **Confirmed rejection**: a definitive rejection plus a successful probe confirming no workflow exists.
- **Uncertain start failure**: any other start failure; the workflow may or may not exist.
- **Start confirmation**: probing `workflow_status` after a failed start.
- **Unresolved start outcome**: a failed probe or non-definitive failure; existence is unknown, never absence.
- **Destructive rollback**: deleting the job row and its source files; only explicit `DELETE` does it now.

## Requirements

### R1 · A replay is decided before the engine gate

A repeated upload request whose Idempotency-Key already has a job must get the replay verdict
without resolving or gating an engine.
- **Given** a job for key K and the engine down, **when** a retry of the same request with K arrives, **then** the response is 200 with `Idempotent-Replayed: true`.
- **Given** no job for key K, **when** a request arrives, **then** the engine gate applies exactly as today.

### R2 · The replay fingerprint uses the stored engine

When a request omits the engine, its replay fingerprint must be computed against the engine
stored on the existing job.
- **Given** a job submitted without an explicit engine and the default engine changed afterwards, **when** an identical retry arrives, **then** the response is 200 replay.
- **Given** a job stored for engine A, **when** a retry naming engine B with the same key arrives, **then** the response is 409 `idempotency_conflict`.
- **Given** a job for key K, **when** a retry with different fields or a different file arrives, **then** the response is 409 `idempotency_conflict`.

### R3 · An uncertain start failure keeps the job and the media

An upload submission whose workflow-start outcome is uncertain must keep the job row and the
source files and answer 503 `workflow_unavailable` with a `Location` header.
- **Given** the start call failed and the status probe finds the workflow, **when** the submission finishes, **then** the response is 202.
- **Given** the start call failed and the workflow is absent, **when** the submission finishes, **then** the response is 503 with `Location`, the job row stays `queued` and the source file remains.
- **Given** the status probe also failed, **when** the submission finishes, **then** the response is 503 with `Location` and nothing is deleted.

### R4 · A rejected or unresolved start keeps a new submission recoverable

A new upload or URL submission whose start is definitively rejected or whose status probe
fails must keep the job row and source media and answer 503 `workflow_unavailable` with
`Location`.
- **Given** a definitive rejection and a probe confirming no workflow, **when** the submission finishes, **then** the response is 503 with `Location`, the row and source remain, and a same-key retry starts the original job.
- **Given** a definitive rejection and a failed probe, **when** the submission finishes, **then** the response is 503 with `Location` and nothing is deleted.
- **Given** a definitive rejection and a probe that finds the workflow, **when** the submission finishes, **then** the response is 202 and the row and source remain.
- **Given** an original submission and a keyed replay whose startup attempts compete, **when** either observes rejection or absence, **then** neither deletes the job or source and at most one workflow starts.
- **Given** a replay starts a workflow after another attempt observed absence, **when** that attempt finishes, **then** the job and source remain.

### R5 · A replay never deletes and always confirms

A replay — normal path or insert-race path, upload or URL — of a still-`queued` job must
confirm the workflow's state and must never delete the job row or source files.
- **Given** a `queued` job whose workflow is absent, **when** a replay arrives, **then** the workflow is started and the response is 200 replay.
- **Given** a `queued` job whose workflow is running, **when** a replay arrives, **then** no new start is issued and the response is 200 replay.
- **Given** Temporal unreachable, **when** a replay of a `queued` job arrives, **then** the response is 503 with `Location` and the job remains.
- **Given** two submissions raced on the same fresh key, **when** the loser confirms the winner's job, **then** its response is the replay verdict for the winner's job and no second workflow starts for it.

### R6 · Retries never duplicate a workflow

No sequence of uncertain failures and same-key retries may run two workflows for one job:
the deterministic workflow ID and `REJECT_DUPLICATE` turn a second start into a rejection
the probe confirms.
- **Given** a start whose acknowledgement was lost (workflow running, reply lost), **when** a retry with the same key arrives, **then** exactly one workflow start is recorded for the job and the response is 200 replay.

### R7 · A late workflow start never processes an inactive job

A workflow whose initial or later running-state transition is refused must perform no
downstream media activity or artifact write.
- **Given** cancellation requested after the final submission read and before workflow start, **when** the workflow starts, **then** running-state is refused, the job ends cancelled, and no media activity or artifact write runs.
- **Given** a late workflow start against a cancelled job, **when** it runs, **then** it stops before fetch or prepare and performs no media work.
- **Given** a late workflow start against a deleted job, **when** it runs, **then** it stops with no row or media work.
- **Given** the initial running-state transition is rejected for an upload or URL job, **when** the workflow runs, **then** it produces no engine call, fetch, normalized audio, segments or transcript artifacts.

## Decisions

### D1 · Look the key up inside `before_file`, before the gate

`before_file` parses fields, then looks up the Idempotency-Key; when a job exists it skips `resolve_engine`/`gate_submission` so the handler can give its replay verdict after streaming (the file sha256 is part of the fingerprint; staging cleanup unchanged). Rejected: gating in the handler body after streaming (every gated request uploads its whole file before failing). Details: notes.md#d1

### D2 · The replay fingerprint uses the stored engine

When the request omits the engine, the fingerprint uses `parsed.engine or existing.engine` at every replay and race-path site; the stored job engine never changes. Rejected: re-resolving the default at replay time (M1 drift), or 409 on default drift (the retry was identical and a new key duplicates work). Explicit engines still fingerprint as given.

### D3 · The gateway classifies rejections; routes never guess

`TemporalGateway.start_transcription` raises `WorkflowStartRejected` only for RPC statuses where Temporal guarantees nothing was scheduled: `INVALID_ARGUMENT`, `UNAUTHENTICATED`, `PERMISSION_DENIED`, `NOT_FOUND`, `FAILED_PRECONDITION`; every other failure is uncertain (notes.md#d3). Rejected: treating every `RPCError` as definitive, or classifying in routes (the gateway owns the Temporal contract and the test fake shares the seam).

### D4 · One start-confirmation helper with three outcomes

`_ensure_workflow_started` serves both paths; a job not `queued` or with `cancel_requested` returns unchanged. A replay probes first (existing workflow returns; absent starts it). On any failure the helper probes: found means started; a failed probe is unresolved, never absence; definitive rejection plus confirmed absence is confirmed rejection. Confirmed rejection raises `_StartRejected`, unresolved raises `_StartUnconfirmed`; callers map both to 503 + `Location` and keep state (D5, D7). Rejected: separate upload logic. Details: notes.md#d4

### D5 · Every failed start keeps the media; the 503 carries `Location`

Any failed start — definitive rejection, failed probe or uncertain — keeps the job row and source files and answers 503 `workflow_unavailable` with `Location`; confirmed rejection and unresolved keep distinct details and logs. After `reconcile_job` fails a kept job (`workflow_lost`), a same-key retry returns the failed job and a new key is needed (Risks). Rejected: deleting state on rejection or uncertainty, or answering 202. Details: notes.md#d5

### D6 · Workflow inputs are built from the job row

Both paths build `TranscriptionInput` from the stored `JobRecord` via `_workflow_input` (including `source_url`, null for uploads, and `fetch_wall_timeout_sec` from settings). Rejected: two builders — they would drift again.

### D7 · Never destructively roll back a failed start

No start failure deletes the job row or source files; recovery is the same key and `Location`, and only explicit `DELETE` removes state. Rejected: rollback after a probe confirms absence (a concurrent replay can start the workflow between probe and delete), and distributed claim coordination across PostgreSQL and Temporal (unsafe implicit assumptions). Details: notes.md#d7

### D8 · Enforce job activity at the worker's running-state transition

`JobRepository.mark(..., "running")` requires an active row, and a queued row whose `cancel_requested` is true refuses its startup transition (later running marks behave as before). The workflow stops before the next activity when a running mark is refused, and CPU media activities refuse terminal/missing jobs. The database transition is the guard; no extra read is assumed atomic across PostgreSQL and Temporal. Rejected: trusting submission-side re-reads (the read-to-start gap remains) or in-memory cancellation flags. Details: notes.md#d8

## Assumptions

- D3's rejection set is conservative; because no start failure deletes state (D7), a
  misclassified rejection or failed probe can only retain a job for retry or reconcile, never
  destroy live state.
- D2 changes no fingerprint format and invalidates no stored fingerprint; existing jobs keep
  replaying exactly as today, apart from the default-drift case R2 pins.
- The drift regression test writes `engine_config.default_engine` through
  `EngineConfigRepository.update` directly; the admin API validates engine names against the
  installed-engines table and cannot produce this state while one engine is installed. The
  mechanism under test — the replay path never resolves the default — is identical.
- `reconcile_job` (60 s grace, `workflow_lost`) is the safety net for kept-but-never-started
  `queued` jobs, but pull-only: it runs when the job is next read or streamed; unchanged here.
- The 503 message mentions the Idempotency-Key even for keyless clients, for parity with the
  URL path; a keyless client can still poll the `Location`.
- Triggers: `public-contract` (failure-path status, headers and route descriptions),
  `distributed-side-effects` (Temporal start ambiguity and late starts), `concurrency`
  (competing starts and cancellation), `persistence` (job rows and source files).

## Risks

- Keeping jobs on any failed start grows the `queued` table while Temporal is down or
  rejecting → `reconcile_job` fails never-started kept jobs after the grace when the job is
  next read or streamed; `DELETE` works only once terminal; growth is bounded by submission
  rate and same-key retries recover the original job (D5, D7).
- Upload replays now start a missing workflow instead of returning a stale `queued` row →
  intended (R5). Within Temporal retention `REJECT_DUPLICATE` refuses the restart and the
  probe finds the closed execution; the job then settles through `reconcile_job`, as for the
  URL path today.
- A kept job that `reconcile_job` fails (`workflow_lost`) pins its key: a same-key retry
  returns the failed job instead of starting work → the failure is visible on the job and a
  new key submits; the URL path has this dead-end today and uploads inherit it (D5).
- Cancellation can still race an in-flight step or a workflow start → the database
  running-state transition refuses terminal, deleted and cancellation-requested jobs, and the
  workflow stops before the next activity when its mark is refused (R7, D8); best-effort
  cancellation semantics for an active step are unchanged.
- Two submissions can race on a fresh key → the unique key permits one row, the deterministic
  workflow ID and `REJECT_DUPLICATE` permit one workflow, and neither attempt deletes the row
  or source (D7, R6).

## Rollout & rollback

Single deploy; no migration, no feature flag, no data transformation. Behavior changes are
confined to failure paths (engine down, default moved, Temporal start rejected or failing,
late workflow start): every failed start retains the job and answers 503 with `Location`; a
late workflow against an inactive job stops before media work. The happy path is untouched,
so the suite stays green apart from contract tests rewritten for retained state
(`test_uncertain_start_failure_keeps_job`, `test_definitive_rejection_keeps_new_upload`,
`test_definitive_rejection_with_failed_probe_keeps_new_upload`). Rollback is reverting the
commit; kept jobs settle through the existing `reconcile_job` path.

## Open questions

- None

## Impact

- Packages / directories: `src/mx_transcription/api/` (`transcriptions.py`, `services.py`),
  `src/mx_transcription/persistence/repositories.py`, `src/mx_transcription/workers/`
  (`workflows.py`, `cpu_activities.py`), `tests/` (`test_api.py`, `test_url_submit.py`,
  `test_repositories.py`, `test_fetch_media.py`, `test_workflow.py`, `fakes/workflows.py`),
  `docs/` (`api.md`, `architecture.md`, `openapi.json`)
- Data: no schema change; job rows and source files are kept on every failed start; the
  fingerprint format is unchanged; `mark(..., "running")` now also requires
  `cancel_requested = false`
- Jobs / APIs: both submission routes (failure-path statuses, headers, route descriptions);
  workers refuse a running-state transition for terminal, deleted or cancellation-requested
  jobs and stop media activities for terminal/missing jobs

## Links

- geosp/mx-transcription#10 — API robustness review; this plan implements its P1 section (M1, M2)
- docs/plans/2026-12-13-url-ingestion — the URL ingestion plan; its start-confirmation pattern
  lives in code (`_ensure_url_started`, `transcriptions.py:605-636`) and tests
  (`test_url_submit.py`), which this plan generalizes to uploads

## Phases

| Phase | Title | Status | Tasks |
| --- | --- | --- | --- |
| 01 | Replay before the gate, safe start recovery | done | 15/15 |

## Decision log

<!-- One dated line per change made after approval: YYYY-MM-DD · D1 changed: <what and why>. -->
2026-12-19 · Clarified D1/D4: replays refresh the row after streaming; the start helper re-reads it after probing and returns the current row (404 when deleted), so replay bodies and new starts honor cancel/reconcile/delete. No requirement changed.
2026-12-19 · F1 remediation: R4 rewritten, D4/D5/D7 updated; every failed start retains job row and source media and answers 503 + Location; no start failure deletes state (a concurrent keyed replay or failed probe makes rollback unsafe).
2026-12-19 · F2 remediation: R7/D8 added; uncertain probe outcomes stay unresolved, workers refuse running-state transitions for terminal/deleted/cancellation-requested jobs, and the workflow stops on a refused mark before media activities.
2026-12-19 · Post-review hardening: `_refresh_start_outcome` re-reads the row after probe failures and failed-start probes so stale/deleted rows return current state/404; the running-state guard refuses only queued cancellation-requested startup (later running marks keep prior behavior); `_start_failure_error` unifies 503 construction; refusal logs and confirmed-rejection wording clarified.
