# Impl review round 5 · contract · 2026-12-19

Status: completed. No Blockers or Majors. Reviewed working tree diff against
`4f64b4f5aef360dce586dd1a9c08650941ec5f91`; ran targeted API/URL/service/repository/
activity/workflow suites, `ruff`, `mypy`, `openapi --check`, and `test_openapi.py`.

## Result

Every delivered requirement R1–R7 and D1–D8 has enforcing code and a test that observes the
distinguishing outcome (row/source retention, `Location`, distinct details/logs, start
attempt counts, exact activity refusal messages, deterministic Temporal race tests).

## Nits

1. Duplicated test-local `competing_start` / `reject_after_landing` monkeypatches in
   `tests/test_api.py` and `tests/test_url_submit.py`; accepted (test-local orchestration,
   shared fake seam remains central).
2. Race-path drift tests in `tests/test_api.py` and `tests/test_url_submit.py` did not assert
   stored/replayed engine; fixed by adding `engine == "faster-whisper"` and stored-row checks.
