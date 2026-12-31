# Impl review round 4 · contract · 2026-12-19

Status: completed. Reviewed working tree diff against `4f64b4f5aef360dce586dd1a9c08650941ec5f91`.
Ran targeted API/URL/repository/activity/service/OpenAPI tests.

## Major

- **F1 · Major · `tests/test_fetch_media.py:580-603` (enforcement `workers/cpu_activities.py:152-156,331,401`) · R7, D8.**
  The terminal-job activity test only asserted `internal_error` and no fetch calls; reverting
  `prepare_media`/`finalize_transcript` to `_job` would still raise the same error for a job
  without stored source/result, so the guard was not pinned. Fix: assert the exact
  `job <id> is no longer active` / `no longer exists` message (now covers cancelled/failed/
  complete/deleted for all three activities).

## Nits

- F2: only initial running-mark refusal tested; add later running-mark refusal test.
- F3: R1 promise "without resolving" untested; assert `resolve_engine` is not called on replay.
- F4: D2 engine immutability not asserted in drift tests; assert replay/stored engine.
- F5: D4 queued `cancel_requested` replay early return untested.
- F6: D4 replay start failure whose probe finds workflow (200 replay) untested.
- F7: `fetch_wall_timeout_sec` propagation from settings untested.
- F8: docs/prose omitted that rejection whose probe finds workflow returns 202.
- F9: duplicated competing-start/reject-after-landing helpers and hardcoded workflow ids.
- F10: `_start_unconfirmed_error` / `_start_rejected_error` duplicated error construction.
- F11: fake duplicate-workflow-ID guard never exercised.
