# Impl review round 5 · scope and composition · 2026-12-19

Status: completed. No Blockers or Majors. Scope matches the plan: replay lookup is per
request before the gate, four fingerprint sites use the stored engine, start confirmation is
shared by upload/URL and replay/race paths, no failed start deletes state, and running-mark
guards cover all workflow running transitions plus CPU media entry points.

## Nits

1. Replay probe-failure branch did not refresh a cancelled/deleted row; fixed with
   `_refresh_start_outcome` and tests.
2. Real-Temporal same-key duplicate replay via `TemporalGateway`/`REJECT_DUPLICATE` is not
   driven end-to-end; accepted (unit tests cover RPC classification; fake and helper probe
   cover duplicate/landed behavior; workflow/cancellation tests cover real Temporal).
3. Absence-then-replay race was upload-only; fixed with URL counterpart test
   `test_url_replay_start_after_other_attempt_observes_absence_keeps_job`.
4. URL replay restart from stored row lacked field assertions; fixed with
   `test_url_replay_starts_missing_workflow_from_stored_row` including timeout propagation.
