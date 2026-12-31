# Impl review round 3 · failure and retry · 2026-12-19

Status: completed. No Blocker or Major findings. Reviewed `git diff 4f64b4f` (working tree
changes included). Verified helper behavior via `api/services.py`, `repositories.py`,
`workers/workflows.py`, `workers/cpu_activities.py` and existing tests.

## Nits

- `docs/api.md:29` — cancel 503 does not leave the job unchanged; `cancel_requested` is already set.
- `repositories.py:596-610` — a queued `cancel_requested` job with a failed cancel can be
  reconciled to `failed/workflow_lost` before becoming `cancelled`; pre-existing reconcile
  semantics, out of scope (Non-goals).
- `workflows.py:87-104,215-227` — pre-existing `_finish_uninterruptible` can raise a pending
  mark's `ActivityError` ahead of a pending cancellation; unchanged helper.
- `workflows.py:247-251` — follow-up cancelled mark result is ignored; narrow double-failure.
- `api/transcriptions.py:688-692` — a terminal/delete landing after the final re-read is safe
  because worker running-mark guard refuses it; no-op workflow until retention is intended.
- `api/transcriptions.py:551-553` — replay refresh is by job id only (delete/recreate under
  same key returns 404 for old id), per Task 3.1.
- Pre-existing ordering nits (`artifacts.put` before start, create rollback, race winner
  delete) accepted as J16.
- Replay pre-probe failure maps to `_StartUnconfirmed` without attempting start, matching D4.
- URL downloading cancellation cleanup deletes source data outside explicit DELETE; it is
  pre-existing cancellation-download cleanup, not failed-start rollback (D7).
- Replay of a queued `cancel_requested` job returns early without probing, matching D4.
