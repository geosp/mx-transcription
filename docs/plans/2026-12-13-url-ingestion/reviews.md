# Reviews · URL ingestion via a yt-dlp fetcher service

## 2026-12-13 · design-review · whole plan · round 1 · changes-requested
Reviewers: fresh reader ✅ · codebase fit ✅ · zoom out ✅

| ID | Sev | Lens | Finding | Resolution |
| --- | --- | --- | --- | --- |
| F1 | Blocker | codebase fit | URL job can't be inserted at submit: `source_*` columns NOT NULL, no post-create write, `SourceOut` requires them; 0002 adds only `source_url` (zoom out concurs) | fixed: migration 0002 nullable source columns + JobRecord/SourceOut optional + set_source (What changes, R14, D6, tasks 2.3/3.3/4.3) |
| F2 | Major | codebase fit | 409 "URL ingestion disabled" has no defined ErrorCode; `api/errors.py` not in Impact/tasks | fixed: new ingestion_disabled ErrorCode (R15, D7, task 3.1) |
| F3 | Major | codebase fit | Compose secret convention (`${X:?}`) breaks inert upgrade; FETCH_* need optional defaults; FETCH_TIMEOUT_SEC missing from compose | fixed: task 5.1 optional defaults ${X:-}, FETCH_TIMEOUT_SEC both sides, .env.example optional block |
| F4 | Major | codebase fit | R5 scheme scenario self-contradictory (refused at submit = no job to fail `media_unavailable`) | fixed: R13 refuses at submit 422 validation_error, no job; R5 keeps fetcher guard |
| F5 | Major | codebase fit | Fetched bytes skip upload-path media validation (extension allowlist + `validate_media_header`) | fixed: D6 reuses validate_media_header/check_filename -> media_invalid (task 4.3) |
| F6 | Major | fresh reader | Summary "anything yt-dlp supports" overstates refused scope (playlists/live/auth) | fixed: Summary says refused cases; config-off stated |
| F7 | Major | fresh reader | "slice" progress model never defined; slice reshuffle also flagged unnecessary (zoom-out N1) | fixed: Terms defines progress slice; D5 no reshuffle (zoom-out N1 adopted) |
| F8 | Major | fresh reader | D1/D2/D6/D8 and the error-mapping table "only in notes.md" — plan can't stand alone | contested: writing.md rule 4 prescribes Details: notes.md#dX; the rules themselves are Requirements/Decisions |
| F9 | Major | fresh reader | Assumptions justify with issue-#3 text not reproduced | contested: Links gives the issue's one-line gist per writing.md rule 5 |
| F10 | Major | fresh reader | R11 bundles "OpenAPI matches" with no scenario/mechanism | fixed: R11 is capabilities only; openapi check is task 3.3 + existing test_openapi.py |
| F11 | Major | fresh reader | R3/R5/R7 each hold multiple rules | fixed: split into R3/R12, R5/R13, R7/R14 |
| F12 | Major | fresh reader | D7 "409-style (engine-gate error style)" jargon + collision with 409 conflict | fixed: named code ingestion_disabled (R15) |
| F13 | Major | fresh reader | Phases table shows no mechanism tying What-changes to the 26 tasks | contested: the 26 tasks are the phase file; plan.md links Phases by design |
| F14 | Major | zoom out | Resolve-then-connect guard doesn't close DNS rebinding (documented as closed) | fixed: connect-time socket-level guard closes rebinding+redirect (R5, D3, notes d3) |
| F15 | Major | zoom out | `fetch_media` has heartbeat timeout but no start-to-close timeout | fixed: start_to_close = FETCH_TIMEOUT_SEC + 120 (task 4.1, notes d6) |
| F16 | Major | zoom out | `HeartbeatPacemaker` doesn't write job progress; `downloading` would sit at 0 | fixed: set_progress in fetch_media; pacemaker carries details only (D6, task 4.3) |
| N1 | Nit | fresh reader | Summary config-optional aspect missing; diagram path `/transcriptions/...` missing `/api/v1`; diagram skips staging | fixed: Summary rework (path with /api/v1, staging, config-off line) |
| N2 | Nit | fresh reader | cpu-worker / engine / put_file / source_key / "engine-gate error style" / `transcription-cpu` / `SourceOut` used unexplained | fixed: Terms defines cpu-worker, engine; D6 glosses set_source/put_file usage |
| N3 | Nit | fresh reader | Fingerprint stated 3× (Terms/D4/R3); SSRF controls restated 4× | fixed: Terms gives the fingerprint definition; R3/R12 state rules without mechanism; SSRF set in Summary+D3+R5 only |
| N4 | Nit | fresh reader | R10↔cancel cleanup wiring implicit; D6 source-field writer ambiguous | fixed: R10 wiring in notes d6 (abort deletes staging file); D6 names set_source as the writer |
| N5 | Nit | codebase fit | BoundedFileWriter reserves its own temp path; notes describes a constructor it doesn't have | fixed: notes d6 uses BoundedFileWriter's own staging file |
| N6 | Nit | codebase fit | Fetcher-side wall-time cap env source unspecified | fixed: compose passes FETCH_TIMEOUT_SEC to the fetcher (task 5.1, notes slices note) |
| N7 | Nit | codebase fit | On fetch failure the failing stage stays `preparing`; no task sets `downloading` | fixed: task 4.1 verify — failing stage downloading |
| N8 | Nit | codebase fit | Task 5.1 omits fetcher build context/image naming convention | fixed: task 5.1 names build context + image |
| N9 | Nit | codebase fit | R1 public-video scenario only verifiable by manual smoke — state it | fixed: R1 scenario 2 marks smoke-verified |
| N10 | Nit | codebase fit | Rollout lacks worker-before-API ordering note for `source_url` payloads | fixed: Rollout gained worker-before-API ordering line |
| N11 | Nit | zoom out | `x-filename` can differ across retries → orphaned source object; clean prefix before final put | fixed: source/ prefix cleanup in task 4.3 / notes d6 |
| N12 | Nit | zoom out | yt-dlp "unavailable" can mask transient errors; retry classification rests on fetcher code choice | accepted: media_unavailable non-retried per issue #3 criteria; fetcher tests cover code choice (notes d8) |
| N13 | Nit | zoom out | With undeterminable duration only the byte cap bounds the download — state it | fixed: Assumptions state byte cap bounds undeterminable-duration downloads |

## 2026-12-13 · design-review · whole plan · round 2 · passed
Reviewers: fresh reader ✅ · codebase fit ✅ · zoom out ✅ (all fresh; closed findings briefed)

| ID | Sev | Lens | Finding | Resolution |
| --- | --- | --- | --- | --- |
| G1 | Major | codebase fit | `${URL_INGESTION_ENABLED:-}` injects empty string; bool coercion crashes Settings on upgrade (config.py:45) | fixed: env_ignore_empty=True (D7, task 2.1) |
| G2 | Major | zoom out | same empty-bool crash (independent raise) | fixed: as G1 |
| G3 | Major | zoom out | task 2.2 contradicted D5 (preparing (0.05,0.1)) | fixed: task 2.2 says unchanged |
| G4 | Major | zoom out | rollback unsafe with null-source URL rows left behind (old SourceOut requires them) | fixed: Rollout adds drain/cancel-before-revert step + docs task 6.3 |
| G5 | Major | fresh reader | Summary showed only the fetcher guard layer | fixed: Summary mentions API-side refusal |
| G6 | Major | fresh reader | mx-transcription-mcp / MxWhisper / artifacts / sniff / probe / helpers unexplained | fixed: Terms glosses added |
| G7 | Major | fresh reader | D6's 63-word sentence | fixed: split into steps |
| G8 | Major | fresh reader | probe check / upload validation referenced without mechanism | fixed: Terms entries (round G6) |
| G9 | Nit | codebase fit | progress 0.05→0.0 regression at preparing mark (fresh reader C4 concurs) | fixed: mark reports 0.05 for URL jobs (D5, task 4.1) |
| G10 | Nit | codebase fit | source_content_type already nullable | fixed: task 2.3/plan wording softened (columns listed are the nullable-ing ones) |
| G11 | Nit | codebase fit | x-filename extension may fail check_filename | fixed: fetcher normalizes extension (task 1.2, notes d1) |
| G12 | Nit | zoom out | x-title fetched, discarded | fixed: header dropped from contract |
| G13 | Nit | zoom out | FFmpeg subprocess could bypass Python guard | fixed: no external downloader configured; R5 qualified |
| G14 | Nit | zoom out | cancel window between put_file and set_source | fixed: uninterruptible commit step (D6, notes d6) |
| G15 | Nit | zoom out | workers-before-api applies to all payloads | fixed: Rollout wording |
| G16 | Nit | zoom out | dangling deployment.md ref left as-is | fixed: task 6.3 drops it |
| N17 | Nit | fresh reader | geo-block omission in Summary; 40-word sentence; RD3/RD4 mild restatements | accepted: nit-level, current wording within budgets |
| N18 | Nit | fresh reader | downloading/preparing slice overlap justified but client regression unseen | fixed: as G9 |

## 2026-12-13 · approved · whole plan (pre-approved by engineer contingent on clean round-2 design review, which passed; approves phase 01)

## 2026-12-14 · impl-review · phase 01 · round 1 · changes-requested
Diff base: `7b50f16..c381db7` (working tree clean)
Reviewers: contract ✅ · failure ✅ · scope ✅ (fresh, blind round; full reports in `reviews/impl-round1-*.md`)
Mechanical check: 0 errors, 0 warnings; all 26 tasks ticked; every `delivers` requirement defined.

Merged duplicates across lenses; each row lists the contributing lens IDs. Severity is the highest raised.
Engineer decision (2026-12-14): fix all Blocker + Majors test-first, defer all Nits to follow-up.

| ID | Sev | Lens(es) | R/D | Finding (one line) | Resolution |
| --- | --- | --- | --- | --- | --- |
| B1 | Blocker | scope·contract·failure (S1/C1/F1) | R7, D8 | Over-cap media: fetcher aborts the already-sent 200 stream at the same `max_bytes` the core writer uses, so the core sees an httpx truncation → retryable `media_unavailable` (retried 3×) instead of non-retryable `media_too_large`; fake over-serves so tests miss it | fixed: `cpu_activities.py` core writer is authoritative (`FETCHER_HEADROOM_BYTES` above the fetcher cap) + `tests/fakes/fetcher.py` now enforces its own cap; `test_fetch_media.py::test_byte_cap_aborts_as_media_too_large` (pinned: headroom=0 → media_unavailable) and `test_workflow.py::test_oversized_download_fails_job_and_stores_nothing` |
| M1 | Major | contract (C3) | R5, D3 | In-process `socket.connect` guard doesn't cover yt-dlp subprocess fetches (Deno installed for YouTube); "every path yt-dlp takes" overstated (egress is the real backstop) | fixed: guard scope stated honestly in plan R5/D3, notes d3, `architecture.md`, fetcher `README.md` (in-process guard on Python sockets; egress/fetch isolation is the backstop for any subprocess path) + `test_dependency_isolation.py::test_fetcher_compose_topology_is_egress_only_plus_the_fetch_network` asserts the fetcher shares no network with any secret holder (also closes C8/N9) |
| M2 | Major | failure (F2) | R7, R10 | Hard kill (SIGKILL/OOM) mid-download leaves a multi-GB `.staging` temp file; nothing sweeps it → disk fills across restarts/deploys | fixed: `FilesystemArtifactStore.prepare()` sweeps age-guarded stale `.staging` files at every service boot; `test_storage.py::test_prepare_sweeps_orphans_at_boot` (pinned) + `test_sweep_removes_only_stale_staging_files` |
| M3 | Major | failure (F3) | R10, D6 | `delete_prefix(source/)` inside the commit lets overlapping retry attempts race → `job.source_key` can point at a deleted object (dangling on an otherwise-complete job) | fixed: deterministic `source_object_key` + atomic `put_file` overwrite, `delete_prefix` removed from the fetch commit; `test_fetch_media.py::test_concurrent_fetches_never_dangle_the_source_key` (pinned) + `test_retry_with_a_newer_filename_leaves_no_orphan` rewritten for the overwrite invariant |
| M4 | Major | contract (C2; F5/S5) | D6, R10 | Uninterruptible commit (put_file→set_source) durability untested; only mid-stream cancel tested, so a regression removing the shield would orphan committed objects silently | fixed (coverage): `test_fetch_media.py::test_commit_finishes_despite_cancellation` drives a cancellation into the commit window and asserts the source still lands |
| M5 | Major | scope (S2; C4) | R9 | R9 "fails after bounded retries" never exercised at the production 3-attempt scope (test overrides to 6, stops at 2) | fixed (coverage): `test_workflow.py::test_persistent_fetch_outage_fails_after_the_bounded_retries` runs the default `FETCH_RETRY` to exhaustion and asserts failure after exactly 3 attempts |
| N1 | Nit | failure·scope (F6/S4) | D6 | `HeartbeatPacemaker.update` never called → heartbeats carry no byte detail | deferred: follow-up (nit) |
| N2 | Nit | scope (S6) | D7 | `URL_INGESTION_ENABLED=""` `env_ignore_empty` fallback untested | deferred: follow-up (nit) |
| N3 | Nit | scope (S7) | R2 | No golden replay test that pre-change upload history is unchanged | deferred: follow-up (nit) |
| N4 | Nit | scope·contract (S8/C10) | R14 | URL undeterminable-duration → prepare-probe `media_too_long` untested | deferred: follow-up (nit) |
| N5 | Nit | scope (S9) | — | `httpx.Timeout` is per-read idle, not total wall; "client caps at FETCH_TIMEOUT_SEC" overstates | deferred: follow-up (nit) |
| N6 | Nit | contract (C5) | R5 | guard test doesn't restore `socket.connect_ex` → leaks into fetcher test session | deferred: follow-up (nit) |
| N7 | Nit | contract (C6) | R13, D4 | `normalize_submission_url` drops brackets on public IPv6+port → malformed fingerprint | deferred: follow-up (nit) |
| N8 | Nit | contract (C7) | D4 | `url_fingerprint` duplicates `request_fingerprint` → drift risk | deferred: follow-up (nit) |
| N9 | Nit | contract (C8) | R6 | No automated compose-topology test (only documented manual check) | fixed: as M1 (`test_dependency_isolation.py::test_fetcher_compose_topology_...`) |
| N10 | Nit | contract (C9) | R5 | R5 rebinding proven by unit connect test, not fetch-level `backend.open` | deferred: follow-up (nit) |
| N11 | Nit | failure (F4) | D6 | `_record_source` `put_file` without `sha256=` re-reads the whole staged file; writer digest discarded | deferred: follow-up (nit) |
| N12 | Nit | failure (F7) | D6 | Terminal job between read and commit → source artifact committed while `source_key` null | deferred: follow-up (nit) |
| N13 | Nit | failure (F8) | R9 | Retry re-downloads from byte 0 (no resume) → up to 3× egress per failing job | deferred: follow-up (nit) |
| N14 | Nit | failure (F9) | R10, D6 | detach→commit has no `await` today, but a future `await` there would leak the detached staging file on cancel | deferred: follow-up (nit) |

## 2026-12-14 · impl-review · phase 01 · round 2 · changes-requested
Diff: `git -C /home/geo/develop/mx-transcription diff 7b50f16` (working tree, includes round-1 fixes)
Reviewers: contract ✅ · failure ✅ · scope ✅ (all fresh; round-1 findings briefed as decided).
All round-1 Blocker/Major fixes held (B1/M1/M2/M3/M4/M5 not re-raised; boot sweep + byte-cap headroom explicitly cleared by the failure lens). Findings below are new.

| ID | Sev | Lens(es) | R/D | Finding (one line) | Resolution |
| --- | --- | --- | --- | --- | --- |
| M6 | Major | failure·scope (F2-1/S2-1) | R10, D6 | The deterministic-key commit makes each attempt overwrite the one object, but a heartbeat-timeout zombie attempt can overwrite the source object + row after the workflow already advanced → a complete job whose recorded `source_sha256`/artifact ≠ stored bytes (and stray objects on completed/cancelled jobs); the concurrency test only checks the key *resolves*, not row↔object equality | fixed: attempt-scoped `source_object_key(job,attempt)` + `source_attempt` fence column (migration `0003`) + guarded `set_source(...,attempt)` returns won; the losing attempt self-cleans its object and the winner reclaims a superseded key. `test_repositories.py::test_url_source_fields` (higher wins, lower/zombie loses) + `test_fetch_media.py::test_overlapping_attempts_never_clobber_or_dangle_the_source` (pinned: 1→2→zombie-1 leaves exactly `source/2`) |
| M7 | Major | scope (S2-2) | R9, D6 | `FetchClient` uses a blocking sync `httpx.Client`; entering `fetcher.stream` and reading headers runs on the worker event loop, so a slow first-byte (yt-dlp extract) freezes the whole CPU worker (which also hosts workflows) and stops the heartbeat — the trigger that makes M6 routine | fixed: `FetchClient` is now async (`httpx.AsyncClient`, `async def stream`, `async for chunk`) so entering the stream and reading headers never blocks the CPU worker's event loop; the fake fetcher is an `httpx.AsyncBaseTransport`. Client/activity/workflow tests run the async path (`test_fetch_media.py::test_client_*` are async). |
| M8 | Major | contract (C2-2) | d1, R8 | The fetcher's `backend.ALLOWED_EXTENSIONS` is dead/unused, its "kept in sync by tests" comment is false (isolation forbids the import), and `_select_format` doesn't actually map containers to the core allowlist — a legit container the core disallows surfaces as `media_invalid` | fixed: removed the dead `ALLOWED_EXTENSIONS` constant and its false "kept in sync by tests" comment from `backend.py`; the container→MIME map stays for the response header and the core remains the sole extension authority via `check_filename`. |
| M9 | Major | contract (C2-1) | R8 | `noplaylist: True` makes yt-dlp return the first playlist entry, so the `_type=="playlist"` refusal branch may never fire (a playlist transcribes item 1); untested, env-dependent | fixed: `_is_playlist` refuses any playlist shape (`_type`/`type`==`playlist` or a multi-entry `entries` list) regardless of the `noplaylist` reduction; `test_backend.py::test_open_refuses_a_playlist_result` (faked `YoutubeDL`) + `test_is_playlist_covers_every_form_yt_dlp_emits` pin both the refuse and the single-video cases. |
| n-a | Nit | contract·failure·scope | R5/R14/D6/R9 | C2-3 README names a non-existent `guarded_create_connection`; C2-4 unpinned Deno in Dockerfile; C2-5/S2-6 URL undeterminable-duration→probe `media_too_long` untested; C2-6 slack/heartbeat untested; C2-7/S2-1 commit-window artifact-on-nonactive; S2-3 sweep age not tied to `FETCH_TIMEOUT_SEC`; S2-4 headroom abort-boundary untested; S2-5 pacemaker byte detail + module-constant interval; S2-7 wall-budget split across API/worker; S2-8 M5 test asserts against the policy constant, not literal 3 | open (nits) |

## 2026-12-14 · impl-review · phase 01 · round 3 (confirming) · changes-requested
Diff: `git -C /home/geo/develop/mx-transcription diff 7b50f16` (working tree; includes M6–M9 fixes + `migrations/versions/0003_source_attempt_fence.py`)
Reviewers: contract ✅ · failure ✅ · scope ✅ (all fresh; blind — no already-decided block, so the M6–M9 fixes were independently re-checked; full reports in `reviews/impl-round3-*.md`).
Mechanical check: 0 errors, 0 warnings; all 26 tasks ticked; every `delivers` requirement defined.
Note: round_limit is 2; this confirming round 3 was run by engineer request after round 2's Majors were fixed. All three lenses independently converged on the same two themes: (a) the `source_attempt` fence depends on an untracked migration + undocumented schema change; (b) the fence refactor stopped the clobber/provenance corruption (M6's stated guarantee holds) but the D6 "no orphan object" and D5 "monotonic progress" sub-properties still fail under attempt overlap.

Merged duplicates across lenses; each row lists the contributing lens IDs. Severity is the highest raised.

| ID | Sev | Lens(es) | R/D | Finding (one line) | Resolution |
| --- | --- | --- | --- | --- | --- |
| R3-B1 | Blocker | scope·contract·failure | D6, R10 | `set_source`'s fence reads/writes `transcription_jobs.source_attempt`, but the migration that creates it (`0003`) is **untracked** → on a committed-diff/CI/fresh DB, Postgres `set_source` raises `UndefinedColumn` and `alembic check` fails; SQLite passes only via `create_all` from models; plan Impact→Data/Rollout never list the column or migration 0003 | fixed: `0003` is now tracked (in the diff); plan Impact→Data, What-changes and Rollout document `source_attempt`, migration `0003` and the per-attempt key; `alembic upgrade head` applies 0001→0002→0003 and `alembic check` shows no `source_attempt` diff |
| R3-M1 | Major | contract·failure·scope | D6, R7 | Superseded source object survives under attempt overlap: the winner reclaims via `delete_prefix(job.source_key)` reading the **fetch-start snapshot** (NULL when the higher attempt started before the zombie committed), so the lower attempt's `source/<n>` is orphaned on a completed job; a prior `kind="source"` artifact row can also dangle/accumulate; total durable bytes can transiently exceed the cap | fixed: the winning attempt now sweeps every lower attempt's object (`for prior in range(1, attempt): delete_prefix(source_object_key(job, prior))`), keyed off the committed row not the stale snapshot, and `delete_for(kind="source")` drops the superseded artifact row; `test_higher_attempt_reclaims_lower_objects_even_from_a_stale_snapshot` (pinned) |
| R3-M2 | Major | failure·scope | D6 | An attempt that dies between `put_file` and `set_source` (SIGKILL/OOM/DB error) leaves a committed `source/<n>` object with no DB reference; the pre-fence "delete any `source/` objects under the prefix" step was removed and not replaced; boot sweep only cleans `.staging/` | fixed: the same winning-attempt sweep (`range(1, attempt)`) reclaims an object a lower attempt leaked between `put_file` and `set_source`; `test_higher_attempt_reclaims_a_leaked_unrecorded_object` (pinned) |
| R3-M3 | Major | failure·scope | D5, R2 | `set_progress` is unfenced (`only_if_active` only): after a higher attempt commits and the workflow advances to `preparing`, a lingering lower (zombie) attempt's `set_progress(downloading, ~0)` regresses `stage`/`progress` backward, breaking monotonic progress | fixed: `set_progress`/`_update` gained an `attempt` fence (`NULL OR source_attempt <= attempt`); the fetch activity passes its attempt so a zombie's write is refused once a higher attempt committed; `test_set_progress_respects_the_attempt_fence` (pinned) |
| R3-M4 | Major | contract | R14 | R14 scenario 2 (fetcher omits `x-duration-seconds`, media under byte cap but over the duration limit → `prepare_media` probe fails `media_too_long`) has no test; a fetch-guard tightening to reject on `duration is None` would silently break it | fixed: `test_unknown_duration_media_fails_the_probe_as_media_too_long` — `duration=None`, over-limit media under the byte cap → `fetch_media` accepts, `prepare_media` probe fails `media_too_long` |
| R3-N1 | Nit | contract | D4 | `url_fingerprint` copy-pastes `request_fingerprint` with the key swapped → drift risk | open (nit) |
| R3-N2 | Nit | contract | R5, R13 | refused-address/CGNAT set duplicated between `transcriptions._is_refused_literal_ip` and `guard.is_refused` → drift → inconsistent UX | open (nit) |
| R3-N3 | Nit | contract | 4.3 | two source-key builders (`source_key` now unused by the URL path); `keys.py` module docstring stale for URL jobs (leaf is attempt, not sanitized name) | open (nit) |
| R3-N4 | Nit | contract | D6 | source-artifact `artifacts.put(kind="source", …)` derivation duplicated upload↔fetch → drift | open (nit) |
| R3-N5 | Nit | contract | R3 | `from-url` handler re-implements the idempotency/`_replay`/start/503-cleanup orchestration instead of sharing the submit block | open (nit) |
| R3-N6 | Nit | contract | D6 | `HeartbeatPacemaker.update` never called → Temporal heartbeat details always empty | open (nit) |
| R3-N7 | Nit | contract | 1.2 | fetcher `_safe_filename` only remaps `m4s→m4a`, not to the core allowlist; README/notes-d1 overstate "normalized to the allowlist" → false `media_invalid` for exotic containers | open (nit) |
| R3-N8 | Nit | contract | R8 | `test_client_maps_fetcher_codes` omits `unsupported_url`/`refused_address` from the code-map matrix | open (nit) |
| R3-N9 | Nit | contract | R4 | `test_dependency_isolation.py` imports `yaml`, undeclared in core deps (only transitive via `uvicorn[standard]`) → fragile whole-module import | open (nit) |
| R3-N10 | Nit | scope | D5 | monotonic progress is per-attempt not per-run: a retry re-marks `downloading` near 0.0 after bytes flowed | open (nit) |
| R3-N11 | Nit | scope | D1 | `httpx.Timeout(timeout_sec)` is a per-read inactivity cap, not wall; plan "caps the fetch at FETCH_TIMEOUT_SEC" overstates (real bound = start_to_close) | open (nit) |
| R3-N12 | Nit | scope | R7 | `downloading` progress scaled by the 2 GiB cap, so it stays ~0 the whole download (monotonic but not "fraction complete") | open (nit) |
| R3-N13 | Nit | scope | R10 | `STAGING_SWEEP_MAX_AGE_SEC` (6h) not tied to `fetch_timeout_sec` → boot sweep could race a long in-flight download's staging file | open (nit) |
| R3-N14 | Nit | failure | D6 | fence uses `source_attempt <= attempt`; a same-attempt re-`set_source` would overwrite rather than fence (unreachable today, one call per attempt) | open (nit) |
| R3-N15 | Nit | failure | 4.3 | `test_retry_with_a_newer_filename_leaves_no_orphan` runs the same attempt twice → "no orphan" name gives false cross-attempt coverage | open (nit) |

## 2026-12-14 · impl-review · phase 01 · round 4 (confirming) · changes-requested
Diff: `git -C /home/geo/develop/mx-transcription diff 7b50f16` (working tree; migration 0003 now tracked)
Reviewers: contract ✅ · failure ✅ · scope ✅ (all fresh; blind — no already-decided block, so the R3 fixes were independently re-checked; full reports in `reviews/impl-round4-*.md`).
Mechanical check: 0 errors, 0 warnings; all 26 tasks ticked.
No Blocker and **no round-3 Major came back** — R3-B1/M1/M2/M3/M4 all held (fence tracked + documented; winner sweeps all lower objects + drops the superseded artifact row; progress fenced; R14 scenario tested). Round 4 surfaced genuinely new Majors, convergent across ≥2 lenses. **Engineer decision (2026-12-14): waive all round-4 Majors and nits as documented follow-ups and proceed to PR** — no code change in this round (findings logged as `accepted (waived)`; each carries its reason). No Blocker and no Major remains open → impl_review passes.

| ID | Sev | Lens(es) | R/D | Finding (one line) | Resolution |
| --- | --- | --- | --- | --- | --- |
| R4-M1 | Major | contract·failure·scope | R9, D8 | The fetcher's `_classify`/`DownloadError` path maps transient **pre-200** failures (origin 5xx, connection refused/reset, socket timeout, DNS) to `unavailable` (non-retryable) → a transient origin hiccup fails the job `media_unavailable` on attempt 1; the core's 3-attempt retry never runs (d8: reserve `unavailable` for definitive results; use retryable `timeout` for these) | accepted (waived, engineer 2026-12-14): real functional gap; follow-up — retries still fire for core-side transport failures (`httpx.HTTPError`) and uncoded 5xx; a transient origin error during extraction fails non-retryable today |
| R4-M2 | Major | failure·scope | D6, R7 | Reclaim runs only on a **winning** commit, so a lower/last attempt that dies between `put_file` and `set_source`, or whose later attempt fails terminally, leaves a durable `source/<n>` object (up to the cap) with no row reference — reclaimed only on job DELETE; D6 "no orphans" | accepted (waived, engineer 2026-12-14): closing the terminal-attempt crash window fully needs a storage↔DB reconciliation GC (beyond the fence design); bounded (≤1 object/leak), rare (SIGKILL in a ms window on the last attempt), reclaimed on job delete → follow-up |
| R4-M3 | Major | scope (+contract race) | D6, R10 | The `source` artifact write (`delete_for`+`put`) is not attempt-fenced: a zombie that wins `set_source` then resumes its artifact step after a higher attempt's reclaim overwrites the winner's artifact row to point at a deleted object (job row stays correct; no API reads kind=source) | accepted (waived, engineer 2026-12-14): needs an exact two-phase commit overlap; job row (authoritative provenance the fence protects) stays correct and no API path reads the kind=source artifact → follow-up |
| R4-M4 | Major | contract | R7, R10, D6 | No activity-level failing test exercises the fence's losing-attempt path (`_record_source` at a lower attempt after a higher commit) or asserts the `attempt=` progress-fence wiring; all existing tests run winner-order 1→2 or hit the repository directly | accepted (waived, engineer 2026-12-14): coverage gap only; the fenced behavior is verified at repository scope (`test_repositories.py`) and the winner-order reclaim/leak paths are tested → follow-up |
| R4-N1 | Nit | contract·failure·scope | D6 | `HeartbeatPacemaker.update()` never called → heartbeat detail empty; byte detail goes to DB `progress_detail` (D6 wording reversed) | open (nit) |
| R4-N2 | Nit | scope·failure | 1.2/D1 | Fetcher open phase (`extract_info`/`urlopen`) has no wall-clock cap and `create_app(timeout_sec=…)` is dead; only per-chunk `_stream` + core `start_to_close` bound an attempt | open (nit) |
| R4-N3 | Nit | contract | storage | `delete_prefix` protocol docstring ("key starts with prefix") contradicts the path-component filesystem semantics the reclaim correctness depends on (`source/1` must not match `source/11`); a future S3 impl written to the docstring would break the winner | open (nit) |
| R4-N4 | Nit | contract·scope | D4/D6 | `url_fingerprint`↔`request_fingerprint` and `set_source`↔`_update(fence_attempt)` predicate duplication; drift risk | open (nit) |
| R4-N5 | Nit | contract·failure | R8 | No test asserts the fetcher's hardening opts or transient-code choice (`_FakeYdl` records opts/never checks); fetcher 401 → non-retryable `media_unavailable` masks a config fault | open (nit) |
| R4-N6 | Nit | contract·scope | D6/R9 | Plan D6 still says "`put_file` at `source_key(job_id, filename)`" (stale vs per-attempt key); `test_workflow` outage-retry-success uses `FETCH_RETRY` overridden to 6 (not the production 3-attempt budget); no CI runs `alembic check` | open (nit) |
