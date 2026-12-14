# Impl-review round 4 · failure & retry lens (fresh, blind)

Diff: `git -C /home/geo/develop/mx-transcription diff 7b50f16` (working tree). No Blockers; none of the round-3 Majors came back.

## Long-running unit: `fetch_media` side-effect order
1. `HeartbeatPacemaker` (immediate heartbeat + 10 s loop) — `cpu_activities.py:136`.
2. `_job` read — `:140`; `attempt = activity.info().attempt` — `:141`; `BoundedFileWriter` staging temp (A) — `:143`.
3. `fetcher.stream` open + headers — `:149`; duration header check → `media_too_long` — `:156`.
4. first persisted state `set_progress(downloading, 0.0, attempt)` — `:162` (fenced).
5. stream loop write + periodic fenced `set_progress` — `:169-186`; `check_filename`; `writer.detach()` — `:193`; `finally: discard()` — `:203`.
6. `_commit_uninterruptible`→`_record_source`: `put_file(source/<attempt>)` (B) `:235`; fenced `set_source(attempt)` (C) `:236`; if not won → delete own key `:245`; win → sweep `range(1,attempt)` `:258`, `delete_for(source)` `:260`, `artifacts.put` `:261`. On BaseException caller unlinks tmp `:212`.

Reused helpers read at source: `BoundedFileWriter` (files.py), `put_file` (os.replace), `delete_prefix` (filesystem), `sweep_stale_staging` (ONLY `.staging`), `set_source`/`_update` fence, `HeartbeatPacemaker`, `FetchClient.stream/_failure`, fetcher `_classify`.

## MAJOR 1 — Transient failure during extraction/media-open classified `unavailable` (non-retryable) — R9/D8
- `backend.py:75-79` (`_classify`), `:182-187` (media open), `:191-195` (DownloadError); mapped `fetch_client.py:29-37` (`unavailable`=non-retryable).
- A public host 503s/resets/blips during `extract_info`/media-open (pre-200) → `DownloadError` with no unavailable-hint/unsupported token → `_classify`→`FetchError("unavailable")` → 404 → non-retryable `media_unavailable`, fails on first attempt, 3-attempt retry never runs. Only `timeout` producer is `_stream` (post-200). d8's "connection/5xx → retryable `timeout`" unimplemented.
- Note: mid-stream reset on the core side IS retried (`except httpx.HTTPError`); the gap is strictly the extraction/open phase.
- Test: patch `extract_info`/`urlopen` to raise connection/503 → assert `FetchError.code=="timeout"`, today `"unavailable"`.

## MAJOR 2 — Terminal-attempt commit window leaks a durable object / can dangle the artifact row — D6/R7
- `cpu_activities.py:226-269`, `:210-214`, `:216-224`; reclaim depends on `range(1, attempt)` at `:258-259`.
- Object leak: `source_attempt` starts NULL, `maximum_attempts=3`. Attempt 3 streams, `put_file`→`source/3` (durable), then SIGKILL before `set_source`. This is the LAST attempt, so no attempt 4 runs the sweep; row stays `source_key=NULL`, job fails; `source/3` survives forever (sweep only touches `.staging`; object store reclaimed only on job DELETE). D6's "never orphan" holds only when a higher attempt runs, which the retry budget precludes.
- Dangling artifact: death after `set_source` but before `delete_for`/`put` on the last attempt can leave the `source` artifact row pointing at a lower/deleted key. The shield protects cancellation, not SIGKILL; an activity doesn't replay a half-finished commit.
- Tests (`test_fetch_media.py:364-389`) always run a subsequent higher attempt afterward, so the last-attempt/already-completed case is untested.
- Test: activity test at `attempt==maximum_attempts` with `set_source` raising / crash after `put_file`; assert `source/<last>` absent and no `source` artifact row points at a missing key.

## Nits (one line)
- Pre-commit zombie overlap can transiently regress intra-stage `downloading` progress ∈[0,0.05]; self-corrects; cross-stage monotonic (preparing=0.05) holds.
- `_UNAVAILABLE_HINTS` branch effectively dead (both branches return `unavailable`) — root of MAJOR 1.
- Winning `range(1, attempt)` sweep assumes Temporal attempt numbers never reset within a run (no Continue-As-New today) — add a comment/assert.
- Duration of exactly `0` skips the fetch-side check (truthiness) and defers to the probe — matches R14 sc2.

## Checked correct (no finding)
- Cancel while streaming/waiting: CancelledError propagates before commit, staging discarded, no put_file/set_source (R10, `test_workflow.py:334`).
- Cancel during shielded commit: commit completes then job records cancelled (D6) (`test_commit_finishes_despite_cancellation`).
- Post-commit regression fenced out; higher retry proceeds; losing attempt deletes only its own object; per-attempt keys prevent cross-path collision; two runs of one job can't overlap.
