# Round 1 · codebase fit · 2026-12-13

(Retyped from the subagent result; `save-report` only supports the Claude harness.)

All cited anchors verified correct (full list in the reviewer result: transcriptions.py, uploads.py, files.py, keys.py, engines.py, app.py, jobs.py, models.py, migrations/versions/0001, workflows.py, cpu_activities.py, heartbeat.py, compose networks, dependency-isolation tests, engine Dockerfile/tests, registry transport hook, test_workflow stack, docs anchors, spec §14).

## Findings

- Blocker — What-changes/task 2.3/3.3: job row is inserted at submit but `source_filename/source_size/source_sha256/source_key` are NOT NULL (`persistence/models.py:87–91`, `0001:53–57`, `JobRecord` non-optional `repositories.py:67–71`, `SourceOut` requires them `transcriptions.py:75–79`); migration 0002 only adds `source_url`. Also R10's "source key absent" is impossible with NOT NULL source_key. Plan must make the four columns nullable + JobRecord/SourceOut optional (public response-shape change).
- Major — D7/task 3.1: the 409 "URL ingestion disabled" error code is undefined; `api/errors.py` in no task or Impact; no suitable existing code (engine_disabled means a specific engine).
- Major — task 5.1: compose convention marks secrets required (`${ENGINE_API_KEY:?...}`, compose:25); FETCH_* vars need optional defaults (`${FETCHER_URL:-}`) or the inert-upgrade promise breaks.
- Major — R5 scenario 2: refused scheme → "no job to fail media_unavailable" vs API-side refusal; two mutually exclusive outcomes in one scenario.
- Major — D6/task 4.3: fetched bytes skip the upload path's media validation (extension allowlist + `validate_media_header`, `media/sniff.py`); plan should reuse them (map to `media_invalid`) or justify probe-only.
- Nit — task 5.1: FETCH_TIMEOUT_SEC never appears in compose/.env.example though plan promises four new settings.
- Nit — notes d6: BoundedFileWriter reserves its own temp path (`files.py:91`); notes describes a constructor it doesn't have.
- Nit — fetcher-side wall-time cap env source unspecified (task 5.1 gives fetcher container only FETCH_API_KEY).
- Nit — on fetch_media failure the workflow's `step` stays "preparing" (`workflows.py:119,177–181`); no task sets the failing stage to `downloading`.
- Nit — upload jobs still mark progress=0.0 with stage preparing (`workflows.py:121`), outside the new (0.05,0.1) slice; align or document.
- Nit — task 5.1: fetcher service build context/image naming unstated (other services carry them).
- Nit — fresh-reader round1 items (Summary scope line, "slice" term) still unaddressed; frontmatter still `design_review: none` (expected — round in progress).
- Nit — R1 public-video scenario only checkable by manual smoke; state that on the requirement.
- Nit — Rollout: missing worker-ordering note — new API submitting `source_url` against an old cpu-worker fails deserialization until workers update (`workers/types.py:32–41`).

## Tasks vs delivers

26 tasks reach every R1–R11 and D1–D8; build order sound; R2 replay-safety holds; scenarios testable except R5 scheme case and R1 public-video nit.
