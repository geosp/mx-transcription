# Round 2 · zoom out · 2026-12-13

(Retyped from the subagent result. Root cause fixed, not symptom; simplicity/placement good; no re-raised closed findings.)

## Findings

- Major — Rollout: rollback not safe for URL jobs whose download never landed — old code's `SourceOut`/`job_out` require source fields (`transcriptions.py:76–79,192–196`), so a null-source row left behind 500s on GET/list/SSE after revert. Needs a drain/cancel step in the rollback runbook.
- Major — D5 vs task 2.2 contradiction: task 2.2 still says `preparing (0.05, 0.1)` — exactly what D5/notes reject; one dict in `domain/jobs.py`.
- Major — D7/task 5.1: empty-string bool from `${URL_INGESTION_ENABLED:-}` crashes `Settings()` at startup for api/workers/migrate (`config.py:45` lacks `env_ignore_empty`); defeats the inert upgrade. (Same as codebase-fit Major.)

## Nits

- `x-title` streamed but nothing stores or shows it — fetched and discarded.
- R5 "every socket" overclaims: image ships FFmpeg, which yt-dlp could delegate segment fetches to (subprocess, unguardable); pin/no external downloader or qualify wording.
- Progress moves backward at the preparing mark after downloading (0.05→0.0) — same tension as the 2.2/D5 conflict.
- Rollout note: `source_url` is in every new payload (dataclass serialized whole), so workers-before-api is mandatory for all jobs, not just URL jobs.
- R10: a cancel landing between `put_file` (commits via `os.replace`) and `set_source` can leave a committed object with null `source_key`; cleanup path needed.
- Task 6.3 leaves the dangling `docs/deployment.md` reference in compose line 1 instead of dropping it.
