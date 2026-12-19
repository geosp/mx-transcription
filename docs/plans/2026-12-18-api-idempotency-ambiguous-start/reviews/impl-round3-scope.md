# Impl review round 3 · scope and composition · 2026-12-19

Status: completed. No Blocker or Major findings. Verified scope against the plan and ran
`tests/test_api.py tests/test_url_submit.py tests/test_repositories.py tests/test_services.py`
and `tests/test_openapi.py`.

## Nits

1. **Nit — `_mark_running` refusal + existing cancelled/`downloading` cleanup drops committed URL source.**
   Location `workers/workflows.py:247-251`, `repositories.py:252-281`; R7/D8. A URL fetch that
   committed its source before cancellation could be cleaned up because the refused preparing
   mark left stage `downloading`. Test: URL report/cancel race test.
2. **Nit — `docs/api.md:29` cancel 503 wording.** Job is not unchanged because
   `cancel_requested=true` was persisted before Temporal cancel failed.
3. **Nit — CPU activity refusal tested only for cancelled.** Location `tests/test_fetch_media.py:573-592`;
   R7/D8. Extend over `failed`/`complete`/deleted rows.
4. **Nit — `workflow_lost` replay dead-end untested.** D5/Risks; add API test driving
   queued -> failed/workflow_lost -> same-key replay without a start.
5. **Nit — URL R4 rejection-with-workflow-present and competing-start unpinned.** Location
   `tests/test_url_submit.py:114-157`; R4 bullets 3–5, R5 shared helper.
