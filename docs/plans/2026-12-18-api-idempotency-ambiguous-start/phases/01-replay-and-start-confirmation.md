---
phase: 1
title: Replay before the gate, safe start recovery, docs
status: done
branch: fix/10-idempotency-ambiguous-start
base: 4f64b4f5aef360dce586dd1a9c08650941ec5f91
delivers: [R1, R2, R3, R4, R5, R6, R7]
design_review: { status: passed, rounds: 2, last: 2026-12-18 }
impl_review: { status: passed, rounds: 5, last: 2026-12-19 }
approved: 2026-12-18
---

# Phase 01 · Replay before the gate, safe start recovery

## Goal

A retry of an accepted upload submission always reaches the original job regardless of
engine or Temporal state, no failed workflow start deletes the job row or source media, and
a late workflow start never processes an inactive job. Both submission paths share one
start-confirmation helper.

## Tasks

### 1. Start-failure classification seam

- [x] 1.1 Add `WorkflowStartRejected` to `api/services.py`; raise it from
  `TemporalGateway.start_transcription` only for D3's definitive RPC statuses; give
  `RecordingGateway` a `reject_start` flag raising it (R4, D3). No route behavior changes
  yet. Verify: `uv run mypy` and `uv run pytest -q` green.

### 2. Regression tests (red before the fix; shapes in notes.md#tests)

- [x] 2.1 `test_replay_while_engine_is_down`: keyed submit → 202; `fake_engine.down = True`;
  retry → 200 + `Idempotent-Replayed: true`, one recorded start (R1).
- [x] 2.2 `test_replay_after_default_engine_change`: keyed submit without engine → 202; move
  `engine_config.default_engine` via `EngineConfigRepository.update`; identical retry → 200
  replay; retry naming a different explicit engine with the same key → 409
  `idempotency_conflict`; retry with a different file → 409 (R2, all three scenarios).
- [x] 2.3 `test_upload_recovers_lost_start_acknowledgement`: monkeypatch
  `gateway.start_transcription` to record then raise `TimeoutError`; submit → 202; job row
  and source file exist; keyed retry → 200, exactly one recorded start (R3, R6).
- [x] 2.4 Rewrite `test_workflow_start_failure_rolls_back` as
  `test_uncertain_start_failure_keeps_job`: `fail_start` → 503 with `Location`; row stays
  `queued`, source file remains; `fail_start` off → keyed retry → 200, one recorded start
  (R3).
- [x] 2.5 `test_unreachable_temporal_keeps_upload_job`: `fail_start` + `unreachable` → 503
  with `Location`; retry while unreachable → 503; restore both → retry → 200, one recorded
  start (R3, R5).
- [x] 2.6 `test_definitive_rejection_keeps_new_upload`: `reject_start` → 503 with
  `Location`; job row and stored files remain and a same-key retry starts the original job
  (R4).
- [x] 2.7 `test_definitive_rejection_with_workflow_present_returns_202`: monkeypatch the
  start to mark the workflow running then raise `WorkflowStartRejected`; submit → 202, row
  kept (R4).
- [x] 2.8 `test_replay_starts_missing_workflow`: submit → 202; pop the workflow status;
  keyed retry → 200 replay and the workflow started again (R5).
- [x] 2.9 `test_race_path_confirms_the_winner_s_job`: stub
  `jobs.get_by_idempotency_key` to miss on every pre-insert lookup, so the loser reaches
  `create` and the `DuplicateIdempotencyKey` branch with the winner's workflow absent; clear
  `gateway.started` first, then the loser → 200 replay and exactly one start recorded for the
  job (R5).
  Verify for 2.1-2.9: each fails for the reason in notes.md#tests pre-fix, except 2.6.

### 3. Fix the upload path

- [x] 3.1 `before_file`: parse fields, then look up the Idempotency-Key; when a job exists,
  skip `resolve_engine`/`gate_submission` and store it in `accepted`; the handler refreshes the
  stored job row by id after streaming so a concurrent cancel/reconcile is honored, and does
  not repeat the Idempotency-Key lookup — this replaces the post-stream lookup at
  `transcriptions.py:531-534` (D1, R1, R5).
- [x] 3.2 Add `_workflow_input(job, settings)` and `_ensure_workflow_started` (which re-reads
  the job row before checking its status) with
  `_StartRejected`/`_StartUnconfirmed` per notes.md#d4; rewrite `_ensure_url_started` as a
  caller mapping both outcomes to its 503 + `Location`; the URL replay and race branches
  fingerprint with `parsed.engine or existing.engine` (D2 applies to both paths) (D4, D6).
  Verify: URL tests green; observable behavior unchanged apart from D2's drift case.
- [x] 3.3 Handler: replay branch fingerprints with `parsed.engine or existing.engine`, then
  `_replay` + confirm(`replay=True`); the race path recomputes the fingerprint against the
  reloaded winner's engine the same way, then confirms; both replay branches map
  `_StartRejected` and `_StartUnconfirmed` to 503 with `Location` and never delete (D4); a
  new submission routes through the helper — `_StartRejected` keeps the job and answers 503 with `Location`, `_StartUnconfirmed` keeps the job and answers 503 with `Location` (D2, D5, R2, R3, R5).
  Log a WARNING naming the classification and job id on both failure outcomes — today's
  `logger.exception` at `transcriptions.py:594` is the only server-side trace and must not be
  lost. Verify: all of section 2 green.

### 4. Docs and full verification

- [x] 4.1 Update the module docstring's lifecycle steps (steps 1-3 describe the gate → stream
  → lookup order, step 4 the start failure), the upload route description, `docs/api.md`
  (error table line 29, upload section; qualify the URL section's retry advice at line 70
  with the `workflow_lost` dead-end) and `docs/architecture.md` (the Submit step: keyed
  replays are looked up before engine resolution; no failed start removes the row
  and files) for the new 503 semantics and replay-while-degraded behavior; regenerate
  `docs/openapi.json` (D5). Verify:
  `uv run python -m mx_transcription.api.openapi` then `--check` exits 0;
  `uv run pytest tests/test_openapi.py -q` green.
- [x] 4.2 Full verification: `uv run ruff check .`, `uv run mypy`,
  `uv run pytest -q` — every test green; contract tests updated for retained state. Verify:
  commands exit 0.

### 5. Independent review remediation (F1, F2)

- [x] 5.1 Classify a failed status probe as unresolved, not absence; retain the job row and source media on every failed start and map confirmed rejection and unresolved outcomes to 503 with `Location` for upload and URL paths (R4, D4, D5, D7). Verify: `test_definitive_rejection_keeps_new_upload`, `test_definitive_rejection_with_failed_probe_keeps_new_upload`.
- [x] 5.2 Remove destructive upload rollback; upload and URL submissions and replays share the retained-state contract (R4, R5, D7). Verify: `tests/test_api.py` and `tests/test_url_submit.py`.
- [x] 5.3 Refuse `mark(..., "running")` when the job is terminal, deleted or `cancel_requested`; make the workflow stop on a refused running mark before downstream activity; refuse terminal/missing jobs in CPU media activities (R7, D8). Verify: `test_repositories.py`, `test_fetch_media.py`, `test_workflow.py` tests.
- [x] 5.4 Add deterministic Temporal tests for cancellation between final read and start, late workflow starts against cancelled/deleted jobs, upload/URL equivalence, and absence of media activities and artifact writes (R7). Verify: `tests/test_workflow.py`.
