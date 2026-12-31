# Notes · Make submission retries safe when an engine or Temporal is unavailable

Evidence and mechanics behind plan.md. Linked from the Decisions and tasks.

## Evidence · revalidation on main (4f64b4f)

Issue #10's P1 section, revalidated by reading `main` on 2026-12-18.

**M1 — gate before replay lookup.** Upload flow in `api/transcriptions.py`:

- `before_file` (lines 509-519) runs when the file part's headers finish, before any file
  bytes stream: `parse_fields` → `resolve_engine` → `gate_submission`. A down engine raises
  503 `engine_unavailable`; an unknown or moved default raises 422; a disabled engine 409.
- The Idempotency-Key lookup happens only after the file streamed and was hashed
  (lines 531-534), so a keyed retry of an accepted request dies in the gate first.
- The URL path has the opposite order: lookup and `_replay` (lines 699-704) before
  `gate_submission` (line 706), so its replays survive engine outages.
- The fingerprint (`request_fingerprint`, lines 296-309) embeds the resolved engine, so a
  default-engine change also breaks the comparison even if the gate passed. The URL path
  resolves and fingerprints *before* its lookup (lines 697-704), so it keeps this half of
  the defect; task 3.2 gives it the same stored-engine fingerprint.

**M2 — delete on any start exception.** Lines 582-599: `start_transcription` raises →
`logger.exception` → `jobs.delete(job_id)` → `store.delete_prefix(job_prefix(job_id))` →
503 "could not start the transcription workflow". The start call is
`client.start_workflow(..., id_reuse_policy=REJECT_DUPLICATE)`
(`api/services.py:70-77`); a failure after Temporal accepted (lost reply, timeout, server
restart) leaves the workflow running against a deleted job row and deleted media, and the
client — which never received a 202 — has no `Location` and, with the key freed by the
delete, no way to find the job again.

The URL path already implements the safe pattern (`_ensure_url_started`, lines 605-636):
keep the row, probe `workflow_status` after a failed start, answer 503 with `Location`, and
on replay probe before starting. `test_url_submit.py` pins it
(`test_from_url_preserves_reservation_when_temporal_is_down`,
`test_url_submission_recovers_lost_start_acknowledgement`).

**Baseline.** Clean tree; `main` == `origin/main`; `uv run pytest -q` → 215 passed,
6 deselected (`postgres`, `real_engine`, plus the ffmpeg-gated ones run here).

**Why one engine makes the drift test awkward.** `transcription/capabilities.py` `ENGINES`
holds one row (`faster-whisper`), `config.py` hardcodes its URL/key settings, and the admin
`PATCH /api/v1/engines` validates names against the installed table. A default-engine change
is therefore unreachable through the API in a single-engine test deployment; the test writes
the drifted state through `EngineConfigRepository.update` (plan.md, Assumptions).

## D1 · `before_file` mechanics

`receive_upload` (`api/uploads.py`) invokes `before_file(fields)` once, when the file part
begins — all form fields are parsed and at most the first chunk's bytes are staged
(`uploads.py:188-192`). Exceptions raised there propagate
through `_upload_errors()` as HTTP errors and the staging file is cleaned up; the handler's
`finally: upload.path.unlink(missing_ok=True)` covers the streamed case. Putting the keyed
lookup here keeps fail-fast gating for new submissions (a bad engine still 503s before the
client streams 100 MB) while letting a keyed retry skip the gate. The file still streams for
replays because its sha256 is part of the fingerprint; a replay that 409s leaves the staged
copy to the `finally` cleanup, as today.

## D3 · RPC status classification

| Status on `start_workflow` | Meaning | Classification |
| --- | --- | --- |
| `INVALID_ARGUMENT` | bad request shape (e.g. unregistered workflow type) | definitive |
| `UNAUTHENTICATED` / `PERMISSION_DENIED` | auth/ACL refused the call | definitive |
| `NOT_FOUND` | namespace does not exist; the call never entered the system | definitive |
| `FAILED_PRECONDITION` | e.g. namespace retiring; refused before scheduling | definitive |
| `ALREADY_EXISTS` | workflow with this ID exists (REJECT_DUPLICATE) | uncertain → probe finds it |
| `UNAVAILABLE` / connection errors | server or network down; outcome unknown | uncertain |
| `DEADLINE_EXCEEDED` | timed out; may have been accepted | uncertain |
| `RESOURCE_EXHAUSTED`, `UNKNOWN`, `INTERNAL`, `DATA_LOSS`, `ABORTED`, anything else | outcome unknown | uncertain |

The conservative default is "uncertain": anything not proven definitive keeps the job.
`ALREADY_EXISTS` needs no special case — the probe finds the workflow and the start counts
as landed.

## D4 · Safety matrix and helper shape

| Start call | Probe after failure | Conclusion | New upload/URL submission | Replay (upload/URL) |
| --- | --- | --- | --- | --- |
| succeeded | — | started | 202 + `Location` | 200 replay |
| rejected | finds workflow | started | 202 + `Location` | 200 replay |
| rejected | confirmed absent | `_StartRejected` | 503 + `Location`, keep | 503 + `Location`, keep |
| rejected | probe failed | `_StartUnconfirmed` | 503 + `Location`, keep | 503 + `Location`, keep |
| uncertain | finds workflow | started | 202 + `Location` | 200 replay |
| uncertain | absent | `_StartUnconfirmed` | 503 + `Location`, keep | 503 + `Location`, keep |
| uncertain | probe failed | `_StartUnconfirmed` | 503 + `Location`, keep | 503 + `Location`, keep |

```python
async def _ensure_workflow_started(job, services, settings, *, replay) -> JobRecord:
    job = await _get_job(services, job.id)
    if job.status != "queued" or job.cancel_requested:
        return job
    if replay:
        try:
            if await services.workflows.workflow_status(job.workflow_id) is not None:
                return await _get_job(services, job.id)
        except Exception as exc:
            raise _StartUnconfirmed() from exc
        job = await _get_job(services, job.id)
        if job.status != "queued" or job.cancel_requested:
            return job
    try:
        await services.workflows.start_transcription(_workflow_input(job, settings))
    except WorkflowStartRejected as exc:
        current, probe_failed = await _probe(services, job, exc, rejected=True)
        if current is not None:
            return current
        if probe_failed:
            raise _StartUnconfirmed() from exc
        raise _StartRejected() from exc
    except Exception as exc:
        current, _ = await _probe(services, job, exc, rejected=False)
        if current is not None:
            return current
        raise _StartUnconfirmed() from exc
    return await _get_job(services, job.id)
```

A failed probe returns `(None, True)` and is classified unresolved; it never proves absence.
`_StartRejected` means a definitive rejection plus a successful probe confirming absence.
Callers map both `_StartRejected` and `_StartUnconfirmed` to 503 with `Location` and keep the
row and source (D5, D7); the two details differ: confirmed rejection keeps "could not start
the transcription workflow", unresolved keeps "workflow start unconfirmed; retry with the
same Idempotency-Key". Both log WARNINGs with the classification and job id. `_StartRejected`
/ `_StartUnconfirmed` are module-internal in `transcriptions.py`.

The upload replay path gains the confirmation call: normal replay (after streaming) and the
`DuplicateIdempotencyKey` race path both do `_replay` then
`_ensure_workflow_started(existing, ..., replay=True)`, mirroring the URL path's lines
702-704 and 738-740. The race branch recomputes the fingerprint against the reloaded
winner's engine (`parsed.engine or existing.engine`) before comparing — D2 applies to the
race path too. Under the race, the loser may start the workflow before the winner; the
winner's start then hits `ALREADY_EXISTS` → uncertain → probe finds it → 202. One workflow
either way.

The probe inherits the Temporal client's deadlines: a half-dead Temporal can delay the
response, exactly as `_ensure_url_started` does today (`transcriptions.py:628`). Not a
regression; bounding the probe is out of scope.

## D5 · Response contract after the fix

| Case | Status | Body code | `Location` | Row / files |
| --- | --- | --- | --- | --- |
| New upload/URL, started (incl. probe-found after failure) | 202 | — | yes | kept |
| New upload/URL, confirmed rejection, absent | 503 | `workflow_unavailable` | yes | kept, `queued` |
| New upload/URL, rejection + failed probe | 503 | `workflow_unavailable` | yes | kept, `queued` |
| New upload/URL, uncertain | 503 | `workflow_unavailable` | yes | kept, `queued` |
| Replay, confirmed or running | 200 | — (`Idempotent-Replayed: true`) | yes | kept |
| Replay, unconfirmable or rejected | 503 | `workflow_unavailable` | yes | kept, `queued` |
| Replay, fingerprint mismatch | 409 | `idempotency_conflict` | — | kept |

A kept `queued` job whose workflow is truly absent is failed `workflow_lost` by the existing
`reconcile_job` on the next `GET` after the 60 s grace
(`persistence/repositories.py:577-602`). That opens a dead-end: once failed, a same-key
retry returns the failed job (`_replay` matches the fingerprint regardless of status,
`transcriptions.py:404`) and never starts work — the key stays pinned to the dead job until
the client uses a new one. The sequence is natural for a 503'd client (poll `Location` after
recovery → `failed` → retry the key), it hits exactly the submissions whose workflow never
started, and the URL path has it today; pre-plan uploads recovered only by losing the row
(M2). Accepted: the failure is explicit on the job, and restarting terminal jobs is out of
scope (Non-goals). The same applies to jobs kept after a definitive rejection (D7).

## Tests · new and changed, with expected pre-fix behavior

In `tests/test_api.py` unless noted; the `wav` fixture and `submit` helper already exist.

| Test | Pins | Pre-fix result |
| --- | --- | --- |
| `test_replay_while_engine_is_down` | R1 | 503 `engine_unavailable` (gate first) |
| `test_replay_after_default_engine_change` | R2 | 422 unknown engine (gate resolves the drifted default) |
| `test_upload_recovers_lost_start_acknowledgement` | R3, R6 | 503, row and files deleted |
| `test_uncertain_start_failure_keeps_job` (rewrite of `test_workflow_start_failure_rolls_back`) | R3 | 503, row and files deleted |
| `test_unreachable_temporal_keeps_upload_job` | R3, R5 | 503, row and files deleted |
| `test_definitive_rejection_keeps_new_upload` (F1 rewrite of `test_definitive_rejection_rolls_back_new_upload`) | R4, D7 | 503 without `Location`, row and files deleted |
| `test_definitive_rejection_with_failed_probe_keeps_new_upload` | R4, D7 | 503 without `Location`, row and files deleted |
| `test_definitive_rejection_with_workflow_present_returns_202` | R4 | 503, row deleted |
| `test_replay_starts_missing_workflow` | R5 | 200 but no second start (replay never confirms) |
| `test_race_path_confirms_the_winner_s_job` | R5 | 200 but no confirmation (same) |

`tests/fakes/workflows.py` gains `reject_start: bool`, raising `WorkflowStartRejected` —
imported from `mx_transcription.api.services`. The lost-acknowledgement tests monkeypatch
`gateway.start_transcription` to record then raise, as
`test_url_submit.py:228-246` already does for the URL path. The race-path test stubs
`services.jobs.get_by_idempotency_key` to miss on every pre-insert lookup, so the loser
reaches `create` and the `DuplicateIdempotencyKey` branch with the winner's workflow absent;
it clears `gateway.started` first so the one-start assertion counts the loser's confirm only.

`docs/api.md` line 29 ("nothing was stored") and the upload section (line 52) gain the
retry-with-`Location` semantics; the URL section (line 70) is the model, and its retry advice
gains the `workflow_lost` dead-end qualification (task 4.1).
`docs/architecture.md`'s Submit step (line 87) documents the old order ("resolves the engine
… only then does it accept the file") and the old rollback ("If Temporal refuses, the row
and files are removed (503)"); both sentences change. The module docstring's lifecycle steps
(`transcriptions.py:9-13` — steps 1-3 describe the gate → stream → lookup order, step 4 the
start failure) and the route description are updated to match;
`docs/openapi.json` is regenerated because the route description feeds it.

## Remediation notes · 2026-12-19 (impl review round 1)

- **Freshness (R5, D5).** `before_file` still skips the engine gate for a keyed replay, but the
  stored row is refreshed by id after the file streams (and `_ensure_workflow_started` re-reads it
  before checking `status`). A concurrent cancel/reconcile during a slow upload is therefore
  reflected in the replay body; a deleted row answers 404; no workflow starts for a non-queued
  job. The helper re-reads once more after a replay probe immediately before starting and returns
  the current row; callers build the replay body from that row. The Idempotency-Key lookup itself
  is not repeated.
- **Replay probe failure.** The replay pre-probe runs outside the start `try` and maps its own
  failure directly to `_StartUnconfirmed`, avoiding a second probe and a mislogged start attempt.
- **Logging.** Both failure outcomes log a WARNING naming the classification and job id with
  `exc_info`; recovered start exceptions (probe finds the workflow) also log a warning, preserving
  the trace the old `logger.exception` provided.
- **Tests added during remediation.** `tests/test_services.py` pins `TemporalGateway`'s D3
  classification; URL and race drift tests pin D2 at every fingerprint site; a fresh-key gate
  test pins R1's second bullet; rejection/probe-failure matrix branches pin D4/R5; stale-row
  cancel/delete tests pin the freshness rule; logging, D6 restart-input and running-workflow race
  assertions complete the suite. `RecordingGateway` now rejects a duplicate deterministic workflow
  ID, matching Temporal's `REJECT_DUPLICATE` intent; `lose_start_ack` and `stub_race_lookups` live
  in `tests/conftest.py`.

## D7 · No destructive rollback on failed start

A failed start never deletes the job row or source media; recovery uses the original key and
`Location`, and only explicit `DELETE` removes a terminal job. The original upload handler
deleted on a definitive rejection after a status probe, which was unsafe in two ways: a
failed probe is not proof of absence, and a concurrent keyed replay (or race-path loser) can
start the workflow after the probe observes absence and before the delete, orphaning a live
workflow and destroying media the client may need. Conditional rollback keyed on the row
alone cannot close the gap without unsafe distributed claims across PostgreSQL and Temporal,
so retaining state is the simplest safe behavior and matches the URL path. Tests:
`test_definitive_rejection_keeps_new_upload`,
`test_definitive_rejection_with_failed_probe_keeps_new_upload`,
`test_concurrent_new_upload_and_keyed_replay_keep_job_and_single_workflow`,
`test_replay_start_after_other_attempt_observes_absence_keeps_job`,
`test_url_definitive_rejection_keeps_new_job`.

## D8 · Running-state transition guard

`JobRepository.mark(..., "running")` requires an active row, and refuses the queued-to-running
startup transition when `cancel_requested` is true (the database update is the atomic guard;
later running marks on an active job keep prior behavior). `TranscriptionWorkflow`
reads the boolean result of every running mark and stops before the next activity when it is
refused, marking an active cancellation-requested row cancelled; a late workflow therefore
performs no fetch, prepare, transcribe or finalize work and writes no artifacts for a
terminal, deleted or cancellation-requested job. CPU media activities (`fetch_media`,
`prepare_media`, `finalize_transcript`) also refuse terminal or missing jobs. Submission
re-reads stay as defense but are not treated as atomic with Temporal. Tests:
`test_running_mark_rejects_cancelled_and_missing_jobs`,
`test_media_activities_refuse_terminal_jobs`,
`test_cancellation_between_read_and_workflow_start_stops_before_media`,
`test_late_workflow_start_against_cancelled_or_deleted_job_stops_before_media` (upload and
URL parametrized).

## Remediation notes · 2026-12-19 (independent implementation review F1/F2)

- **F1 — unsafe rollback during concurrent startup.** `_probe_failed_start` now returns
  `(current_row, probe_failed)`; a raised probe is unresolved (`_StartUnconfirmed`), not
  absence. The upload handler no longer deletes on `_StartRejected`; every failed start
  maps to 503 `workflow_unavailable` with `Location` and keeps the row/source, matching the
  URL path. New deterministic tests cover rejection + failed probe, competing original/replay
  starts, replay starting after an observed absence, and URL rejection retention, preserving
  original job id/source and at most one workflow.
- **F2 — cancellation and late workflow start.** The queued-to-running startup mark refuses
  `cancel_requested` rows in the database update; every running mark requires an active row;
  the workflow checks mark results and stops on refusal; CPU media activities refuse
  terminal/missing jobs. Deterministic Temporal tests
  use explicit events/hooks for cancellation between the final read and start, late starts
  against cancelled and deleted jobs (upload and URL), and assert no fetch/engine calls,
  normalized audio, segments or transcript artifacts.
