# Impl review round 3 · contract · 2026-12-19

Status: completed. Reviewed `git diff 4f64b4f5aef360dce586dd1a9c08650941ec5f91` (working tree).
Ran affected tests and `uv run python -m mx_transcription.api.openapi --check`.

## Findings

- **C1 · Major · `tests/fakes/workflows.py:23-29`, `api/transcriptions.py:675-690`, R5/R6/D4.**
  `RecordingGateway.start_transcription` raised the duplicate-ID error before appending to
  `gateway.started`, so tests could not observe a duplicate start attempt. Removing the
  replay pre-probe branch would still pass the suite. Test that exposes it: record attempts
  before the duplicate check and assert zero extra attempts on replay of a running workflow.
- **C2 · Nit · `tests/test_repositories.py:180` vs `tests/test_postgres.py:63-81`.**
  New `cancel_requested` predicate was tested only on SQLite; mirror the test in PostgreSQL.
- **C3 · Nit · `api/transcriptions.py:761-765` vs `:750-758`.**
  `_ensure_url_started` was a pass-through wrapper duplicating `_ensure_started_with_location`.
- **C4 · Nit · `workers/cpu_activities.py:152-156` vs `stt_activities.py:97-101`.**
  `_active_job` duplicates STT's terminal/missing refusal check.
- **C5 · Nit · `tests/test_url_submit.py:117-156` vs `tests/test_api.py`.**
  URL variants of rejection-with-workflow-present and replay probe failure lacked direct tests.
- **C6 · Nit · `api/transcriptions.py:665-668`.**
  Docstring claimed a second row re-read immediately before starting for non-replay paths.
- **C7 · Nit · `docs/api.md:29`.**
  Cancel 503 wording "job left as it was" was inaccurate because `cancel_requested` is set first.
- **C8 · Nit · `api/transcriptions.py:417-418`.**
  `_replay` re-checked the fingerprint after all four callers already pre-checked it.
- **C9 · Nit · phase task 4.2 wording.** Shared fake and URL lost-ack test changed despite
  the task saying only one pre-existing test changed.
