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

The upload handler will look the key up before gating and fingerprint replays against the
stored engine. One shared start-confirmation helper will serve both submission paths: a
definitive Temporal rejection rolls back a new upload submission unless a status probe finds
the workflow; an unconfirmed start keeps the job and media and answers 503 with `Location` —
**BREAKING** for the documented "nothing was stored" upload contract. Upload replays will
also start a missing workflow instead of returning a stale `queued` row.

Main risks: kept jobs outliving their usefulness, and the narrow window where a misclassified
rejection plus a failed probe deletes a live job (Risks).

## Why

- M1 — `before_file` resolves and gates the engine before the handler looks up the
  Idempotency-Key. While the engine is down, a keyed retry of an accepted request answers 503;
  after the default engine changes, 422 or 409. The URL path looks the key up first and lacks
  the gate half of this defect, but keeps the fingerprint half. Details: notes.md#evidence
- M2 — the upload path deletes the job row and every stored file on any start exception. The
  workflow may be running while the reply was lost; deleting then orphans it and destroys media
  the client never got a 202 for. The URL path already keeps the row and answers 503 with
  `Location`. Details: notes.md#evidence
- Baseline: clean tree, `main` == `origin/main` (4f64b4f), `uv run pytest -q` → 215 passed, 6 deselected.

## What changes

- The upload handler looks up the Idempotency-Key inside `before_file`, before engine
  resolution and gating; a replay skips the gate, and both paths fingerprint replays against
  the stored engine.
- A shared `_ensure_workflow_started` helper serves both paths: it classifies a start failure
  as a definitive rejection or uncertain, and probes the workflow's status before concluding.
- New `WorkflowStartRejected` exception; `TemporalGateway.start_transcription` raises it only
  for RPC statuses where Temporal guarantees nothing was scheduled.
- A new upload submission rolls back only on a definitive rejection. An uncertain start keeps
  the job row and source media and answers 503 with `Location` — **BREAKING** for the
  documented "nothing was stored" contract (the URL path already behaved this way).
- Upload replays (normal path and insert-race path) confirm the workflow's state like the URL
  path does; a replay never deletes.
- Workflow inputs come from the stored row via one builder; uploads stop rebuilding from request fields.
- Docs: module docstring, upload route description, `docs/api.md`, `docs/architecture.md`;
  regenerate `docs/openapi.json`.

### Non-goals

- Issue #10's other findings (persistence and P2 items); this plan covers the P1 section
  only and does not close the master issue.
- Changes to `reconcile_job`'s grace period or failure semantics — the safety net as it stands.
- Worker, workflow or Temporal deployment changes.

## Terms

- **Idempotency-Key**: client-chosen header that makes a submission retryable; the same key
  with the same request returns the original job.
- **Replay**: answering a repeated request with the original job — normally 200 with
  `Idempotent-Replayed: true`; 503 with `Location` when the workflow's state cannot be confirmed.
- **Insert-race path**: the `DuplicateIdempotencyKey` branch — two submissions raced on the
  same fresh key; the loser confirms the winner's job instead of inserting a second one.
- **Deterministic workflow ID**: derived from the job ID (`transcription_workflow_id`, `workers/types.py:28`); `REJECT_DUPLICATE` refuses a second start for one job.
- **Fingerprint**: sha256 of the canonical request (source hash or normalized URL, engine,
  fields), stored on the job row; a mismatch under a known key is 409.
- **Engine gate**: `resolve_engine` plus `gate_submission`'s live checks — 422 unknown, 409 disabled, 503 unreachable.
- **Definitive rejection**: a Temporal RPC status guaranteeing the workflow was never scheduled (D3's list).
- **Uncertain start failure**: any other start failure; the workflow may or may not exist.
- **Start confirmation**: probing `workflow_status` to learn whether the workflow exists after a failed start.
- **Rollback**: deleting the job row and its source files.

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

### R4 · A definitive rejection still rolls back a new upload submission

An upload submission whose start Temporal definitively rejected must delete the job row and
source files and answer 503 — today's contract — unless the probe finds a workflow.
- **Given** a definitive rejection and the probe finds no workflow, **when** the submission finishes, **then** the response is 503 and the job row and files are gone.
- **Given** a definitive rejection but the probe finds the workflow, **when** the submission finishes, **then** the response is 202.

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

## Decisions

### D1 · Look the key up inside `before_file`, before the gate

`before_file` parses the fields, then looks up the Idempotency-Key. When a job exists it
skips `resolve_engine` and `gate_submission` and stores the existing job, so the handler can
give its replay verdict — 200 or 409 — after the file is hashed. The file still streams (its
sha256 is part of the fingerprint); staging cleanup is unchanged. Rejected: moving the gate
into the handler body after streaming — every gated request would upload its whole file
before failing. Cost: one indexed lookup per keyed submission. Details: notes.md#d1

### D2 · The replay fingerprint uses the stored engine

When the request omits the engine, the fingerprint is computed with
`parsed.engine or existing.engine`, reproducing the fingerprint stored at the original
submission — the job's engine never changes. Both paths get this, at every replay and
race-path fingerprint site. Rejected: re-resolving the default at replay time (the M1 defect
— a config change turns an identical retry into 409/503). Rejected: 409 on default drift —
the retry was identical; a 409 pushes the client to a duplicate job under a new key. An
explicit engine still fingerprints as given, so key reuse across engines stays 409.

### D3 · The gateway classifies rejections; routes never guess

`TemporalGateway.start_transcription` raises the new `WorkflowStartRejected` only for RPC
statuses where Temporal guarantees nothing was scheduled: `INVALID_ARGUMENT`,
`UNAUTHENTICATED`, `PERMISSION_DENIED`, `NOT_FOUND`, `FAILED_PRECONDITION`. Every other
failure propagates unchanged and is uncertain (the full table is notes.md#d3). Rejected:
treating every `RPCError` as definitive — several are ambiguous. Rejected: classifying in the
route: the gateway owns the Temporal contract and the test fake classifies at the same place,
so routes never inspect RPC statuses.

### D4 · One start-confirmation helper with three outcomes

`_ensure_workflow_started(job, services, settings, *, replay)` in `transcriptions.py` serves
both paths; a non-queued job returns unchanged. A replay probes first: an existing workflow
returns; an absent one is started (R5's first outcome). On any start failure the helper
probes before concluding: a workflow found means the start landed; a failed probe after a
rejection leaves the rejection standing (the refusal is authoritative). A definitive
rejection with nothing behind it raises `_StartRejected`, every other outcome
`_StartUnconfirmed` (both internal; callers map them, D5). Rejected: a parallel upload
branch — the paths' divergence is the defect class this plan fixes. Details: notes.md#d4

### D5 · An uncertain start keeps the media; the 503 carries `Location`

A new upload submission with an uncertain start keeps the job row and source files and
answers 503 `workflow_unavailable` with `Location: /api/v1/transcriptions/<id>` — the URL
path's existing contract, extended to uploads. The message matches the URL path's even when
no key was sent; after `reconcile_job` fails a kept job (`workflow_lost`), a same-key retry
returns the failed job and a new key is needed (Risks). Rejected: deleting on uncertainty
(M2) or answering 202 (an acceptance the server cannot confirm). Details: notes.md#d5

### D6 · Workflow inputs are built from the job row

Both paths build `TranscriptionInput` from the stored `JobRecord` via one `_workflow_input`
helper, including `source_url` (null for uploads, so the workflow skips `fetch_media`) and
`fetch_wall_timeout_sec` from settings (unused for uploads). The upload path stops building
the input from request fields. Rejected: two builders — they would drift again.

## Assumptions

- D3's rejection set is conservative, and D4 probes before concluding: a definitive rejection
  deletes a job only when the probe confirms absence **or the probe itself fails** (the
  refusal is authoritative then); the residual risk is accepted (Risks).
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
- Triggers: `public-contract` (failure-path status, headers and route description of
  `POST /transcriptions`), `distributed-side-effects` (Temporal start ambiguity),
  `concurrency` (the insert-race path), `persistence` (when rows and files are deleted).

## Risks

- A definitive-rejection status is misclassified while the probe fails at the same moment,
  deleting a live workflow's job → D3's set is deliberately small, D4 probes before
  concluding, and the window needs both a Temporal bug and a probe failure together.
- Upload replays now start a missing workflow instead of returning a stale `queued` row →
  intended (R5). Within Temporal retention `REJECT_DUPLICATE` refuses the restart and the
  probe finds the closed execution; the job then settles through `reconcile_job`, as for the
  URL path today.
- Skipping the gate on replay means a replay no longer verifies the engine can serve the
  request → the job already exists; the gate refuses *new* work and the workflow re-checks at
  runtime.
- Keeping jobs on uncertainty grows the `queued` table while Temporal is down →
  `reconcile_job` fails jobs whose absence is confirmed after the grace, but only when the
  job is next read or streamed; `DELETE` works only once the job is terminal; growth is
  bounded by the outage's submission rate.
- A kept job that `reconcile_job` fails (`workflow_lost`) pins its key: a same-key retry
  returns the failed job instead of starting work → the failure is visible on the job and a
  new key submits; the URL path has this dead-end today and uploads inherit it (D5).
- Two submissions can race on a fresh key: the loser's race-path confirm may start the
  workflow just before the winner's definitive-rejection rollback deletes the row,
  orphaning the workflow, which then fails against the deleted job → narrow, self-limiting,
  no worse than today's race; the unique key and `REJECT_DUPLICATE` bound it.

## Rollout & rollback

Single deploy; no migration, no feature flag, no data transformation. Behavior changes are
confined to failure paths (engine down, default moved, Temporal start failing); the happy
path is untouched, so the full existing suite must stay green apart from the one contract
test this plan rewrites (`test_workflow_start_failure_rolls_back` →
`test_uncertain_start_failure_keeps_job`). Rollback is reverting the commit; kept jobs settle
through the existing `reconcile_job` path.

## Open questions

- None

## Impact

- Packages / directories: `src/mx_transcription/api/` (`transcriptions.py`, `services.py`),
  `tests/` (`test_api.py`, `fakes/workflows.py`; `test_url_submit.py` verify-only), `docs/`
  (`api.md`, `architecture.md`, `openapi.json`)
- Data: no schema change; job rows and source files are kept in one new failure case; the
  fingerprint format is unchanged
- Jobs / APIs: `POST /api/v1/transcriptions` (failure-path statuses, headers, route
  description); `POST /api/v1/transcriptions/from-url` (replay fingerprint now uses the
  stored engine — observable only in D2's drift case); workers unchanged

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
