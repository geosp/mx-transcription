# Impl review round 5 · failure and retry · 2026-12-19

Status: completed. No Blockers or Majors. Reviewed all long-running units, helper behavior,
failure points, retries, cancellation, and overlapping starts; targeted suites passed.

## Nits

1. Failed-start branches did not refresh the row after a probe confirmed absence, so a row
   deleted/terminated during a slow start/probe could receive 503 + `Location` for a deleted
   id. Fixed: `_refresh_start_outcome` re-reads after probe failures and failed-start probes,
   returning a current terminal row or 404 (tests: probe-failure cancel/delete, failed-start
   cancel/delete).
2. `mark_job` refusal log said "gone or finished" even for a queued `cancel_requested`
   refusal. Fixed: log now names "gone, finished, or cancellation requested"; pinned by
   `test_mark_job_logs_cancel_requested_refusal`.
