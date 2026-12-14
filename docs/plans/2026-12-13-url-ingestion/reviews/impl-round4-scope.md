# Impl-review round 4 · scope & composition lens (fresh, blind)

Diff: `git -C /home/geo/develop/mx-transcription diff 7b50f16` (working tree). 0 Blockers; no round-3 Major came back. 3 Majors, 7 Nits.

## F1 · Major — fetcher classifies connection-level failures as `unavailable`; core's 3-attempt retry defeated before it starts
- `backend.py:75-79` (`_classify`), `:182-187` (`urlopen` failure), `:191-195` (`DownloadError`); consumed `fetch_client.py:29-37,117`. Req R9, D8/notes#d8 ("fetcher **must** use `timeout` for HTTP 5xx and connection failures; reserve `unavailable` for definitive removal/privacy/geo").
- The core↔fetcher hop is right (ConnectError→retryable; `test_persistent_fetch_outage_fails_after_the_bounded_retries`). But fetcher→origin maps every non-hinted error (origin 5xx, refused/reset, socket timeout, DNS during extract/open) → `unavailable` → 404 → `media_unavailable` non-retryable; the open phase never yields `timeout`. So no transient failure reaches the 3-attempt budget.
- Scenario: origin transient 503 → `DownloadError(...503...)` → no hint → `FetchError("unavailable")` → job fails on attempt 1.
- Test: fake `YoutubeDL` `extract_info`/`urlopen` raising `DownloadError("... Connection refused")` and `"HTTP Error 503"` → assert `FetchError.code=="timeout"`; today `"unavailable"`.

## F2 · Major — winner-only reclaim sweep leaks a durable object on terminal-failure paths (D6 "no orphans" moved to winner-only scope)
- `cpu_activities.py:250-259` (sweep inside the `won` path). Contract D6/notes#d6 (delete `source/` objects, no orphans) + task 4.3 (`source/` prefix cleanup listed as a fetch step).
- Scenario A: attempt 1 `put_file`→`source/1` (≤2 GiB) then SIGKILL before `set_source`; attempt 2 fails terminally (`media_unavailable`/`media_invalid`); job ends `failed`; `source/1` persists forever (sweep only touches `.staging`; objects reclaimed only on job DELETE). Scenario B: last attempt (3) dies after its own `put_file` — no higher attempt to sweep.
- `except BaseException` (`:212`) only unlinks the staging temp, not a committed object.
- Test: place object at `source_object_key(job_id,1)`; run activity attempt 2 with `fake_fetcher.code="unavailable"`; expect ApplicationError AND empty `source/`. Current tests only cover the sweep when the later attempt commits (`:331-389`).

## F3 · Major — the `source` artifact write is not attempt-fenced: an interleaved zombie overwrites the winner's artifact row pointing at the deleted object
- `cpu_activities.py:236-269` — `set_source` fenced, but post-win `sweep → artifacts.delete_for(source) → artifacts.put(...)` runs unguarded; `ArtifactRepository.put/delete_for` have no attempt condition.
- Scenario: attempt 1 (zombie) `put_file(source/1)` + `set_source` commits (attempt=1, True), then stalls before the artifact step. Attempt 2 commits (1≤2 wins), sweeps `source/1`, writes artifact for `source/2`. Attempt 1 resumes: sweep ∅, `delete_for` removes attempt 2's artifact row, `put` writes a `source` artifact row at the now-deleted `source/1` with attempt-1 sha/size. Job row stays correct (`source/2`) but the artifact provenance is wrong. Plan "What changes": winner reclaims object AND its artifact row; the code comment claims the recorded sha/size/key always describe the object it wrote.
- Test: interleave two `_record_source` with a pause in attempt 1 between `set_source` and `delete_for`; assert surviving artifact `storage_key == job.source_key` and object exists. Existing tests run commits sequentially → miss the window.

## Nits (acceptable, one line)
- Overlap peak is up to `maximum_attempts × max_upload_bytes` durable before winner-sweep/loser-self-delete; final state ≤ cap (per-attempt keys are the approved design).
- Progress fence passes while `source_attempt IS NULL`, so a zombie can interleave intra-slice `downloading` progress before the winner commits (harmless, workflow can't leave `downloading`).
- A fence-refused `set_progress` is ignored → a zombie streams its full cap before `set_source` rejects it (wasted egress only).
- Fetcher open phase (`extract_info`/`urlopen`) has no wall-clock check; `create_app(timeout_sec=…)` is dead; only per-chunk `_stream` cap + core `start_to_close` bound it → a slow-trickle origin can accumulate `to_thread` threads in the fetcher.
- `HeartbeatPacemaker.update()` never called; byte detail goes to DB `progress_detail` instead (functionally equivalent, D6 wording reversed).
- Fetcher 401 (misconfigured key) → no code → default map → non-retryable `media_unavailable`; a config fault surfaces as a media fault.
- `test_workflow.py:286-300` outage-retry-success uses `FETCH_RETRY` overridden to 6; success within the production 3-attempt budget is never run.

## Holds at promised scope (checked, no finding)
Byte cap (core writer authoritative + headroom, tested at activity and workflow scope); duration caps (both R14 scenarios); retry budget × per-attempt keys × `range(1,attempt)` sweep coverage; `set_source`/`set_progress` fences at row scope; R2/R3/R12/R13/R15/R11 scopes; staging crash leak closed (discard + boot sweep).
