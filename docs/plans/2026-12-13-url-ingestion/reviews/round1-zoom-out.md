# Round 1 · zoom out · 2026-12-13

(Retyped from the subagent result; `save-report` only supports the Claude harness.)

Root cause: fixes the cause, not a symptom. Simplicity: mostly minimal; only the preparing-slice reshuffle is unnecessary (N1). Placement: good, follows existing patterns. Network isolation R6/D2 verified sound against compose. Replay-safety R2 and idempotency D4 sound.

## Findings

- Major — What-changes/D6/task 3.3: URL jobs can't be persisted at submit — source columns NOT NULL (`models.py:87–91`), `JobRecord`/`SourceOut` require them; no repository write exists to set `source_*` after creation (`repositories.py:135–247`). Needs nullable columns + a set-source write, or placeholders (which fabricates contract values). (Same as codebase-fit Blocker.)
- Major — D3/R5/notes#d3: resolve-then-connect-by-hostname does not close DNS rebinding (guard sees public IP, connect re-resolves to private, e.g. 169.254.169.254). Needs IP-pinned/socket-level connect filtering, or rebinding must be documented as residual like redirects.
- Major — task 4.1: `fetch_media` gets a 60 s heartbeat timeout but no start-to-close timeout; every other activity pairs them (`workflows.py:127–129,149–151`). Stalled downloads run unbounded / scheduling rejected. Reconcile `FETCH_TIMEOUT_SEC` × 3 retries with activity timeouts.

## Nits

- N1 D5: shifting `preparing` is unnecessary — stages are exclusive, `downloading (0.0,0.05)` can coexist with `preparing (0.0,0.1)`; the shift also strands the hardcoded 0.0 mark (`workflows.py:121`).
- N2 notes d6: `HeartbeatPacemaker` sends heartbeat details only; it never writes `job.progress` — `fetch_media` must call `set_progress` itself.
- N3 notes d6: `x-filename` can differ across retried attempts → orphaned object under `jobs/<id>/source/`; clean the prefix before final put.
- N4 notes d8: yt-dlp wraps transient 5xx as "unavailable" → could surface as permanent `media_unavailable`; classification rests on the fetcher's code choice.
- N5 Assumptions: with undeterminable duration, only the byte cap actually bounds the download — state it.
