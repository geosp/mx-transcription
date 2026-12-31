# Implementation review round 2 · contract · 2026-12-19

Diff base: `4f64b4f5aef360dce586dd1a9c08650941ec5f91` (working tree, uncommitted changes included).

## Contract review · phase 01

Verdict: **no Blockers or Majors found.** Every R1–R6 requirement and D1–D6 rule has enforcing code and at least one pinning test, with Nit-level dead-code/duplication, narrow-race, and observability gaps below.

### 1. Promises → enforcement → tests

#### R1 · Replay before the engine gate
| Promise | Enforced at | Test that fails without it |
| --- | --- | --- |
| Keyed request with existing job skips `resolve_engine`/`gate_submission` (upload) | `src/mx_transcription` no — `src/mx_transcription/api/transcriptions.py:519-536` (`before_file`), handler `547-560` | `tests/test_api.py` `test_replay_while_engine_is_down` |
| Fresh keyed request still hits the engine gate exactly as today | `transcriptions.py:526-535` | `tests/test_api.py:302` `test_fresh_keyed_submission_is_still_gated` (engine down 503, unknown engine 422, no job) |
| URL replay decided before resolve/gate | `transcriptions.py:808-815` | existing `tests/test_url_submit.py:92,168` |

#### R2 · Replay fingerprint uses the stored engine
| Promise | Enforced at | Test |
| --- | --- | --- |
| Omitted engine → `parsed.engine or existing.engine` at every replay site | `transcriptions.py:552-554` (upload replay), `595-597` (upload race), `811` (URL replay), `850` (URL race) | upload drift: `test_replay_after_default_engine_change`; upload race drift: `test_race_path_confirms_the_winner_s_job`; URL drift: `test_url_replay_after_default_engine_change`; URL race drift: `test_url_race_path_confirms_winner_after_default_engine_change` |
| Explicit engine B under key for engine A → 409 | same sites (explicit engine is not rewritten) | both drift tests |
| Different fields/file → 409 | `_replay` fingerprint compare `transcriptions.py:409-414` | `test_idempotency` (fields), `test_replay_after_default_engine_change` (file) |
| New submissions still fingerprint the resolved engine | `transcriptions.py:562, 816` | existing acceptance tests |

#### R3 · Uncertain start keeps job and media, 503 + `Location`
| Promise | Enforced at | Test |
| --- | --- | --- |
| Start failed + probe finds workflow → 202 | `transcriptions.py:711-720`, handler `617-629` | `test_upload_recovers_lost_start_acknowledgement`; URL `test_url_submission_recovers_lost_start_acknowledgement` |
| Start failed + workflow absent → 503 + `Location`, row `queued`, source kept | `transcriptions.py:625-626, 653-658, 728-731` | `test_uncertain_start_failure_keeps_job` |
| Probe also failed → 503 + `Location`, nothing deleted | `transcriptions.py:711-727, 653-658` | `test_unreachable_temporal_keeps_upload_job`; URL `test_from_url_preserves_reservation_when_temporal_is_down` |
| URL path preserves existing contract | `transcriptions.py:743-747` | URL preservation tests above |

#### R4 · Definitive rejection still rolls back a new upload
| Promise | Enforced at | Test |
| --- | --- | --- |
| Gateway raises `WorkflowStartRejected` only for D3 statuses | `services.py:51-64, 85-97` | `tests/test_services.py::test_temporal_gateway_raises_rejected_for_definitive_statuses`, `...propagates_uncertain_failures_unchanged` |
| Rejection + probe absent (or probe failed) → 503 without `Location`, row/files deleted | `transcriptions.py:687-710`, handler `619-624` | `test_definitive_rejection_rolls_back_new_upload`, `test_definitive_rejection_with_failed_probe_rolls_back_new_upload` |
| Rejection + probe finds workflow → 202, row/files kept | `transcriptions.py:688-696` | `test_definitive_rejection_with_workflow_present_returns_202` |
| Routes never inspect RPC statuses | `tests/fakes/workflows.py:23-24`; no `RPCStatus` in `transcriptions.py` | `test_services.py` + rejection tests |

#### R5 · Replay never deletes and always confirms
| Promise | Enforced at | Test |
| --- | --- | --- |
| Queued replay, workflow absent → started, 200 replay | `transcriptions.py:673-685`, replay branches | `test_replay_starts_missing_workflow`, race tests |
| Queued replay, workflow running → no start, 200 | `transcriptions.py:673-676` | `test_idempotency`, `test_race_path_does_not_restart_running_workflow` |
| Temporal unreachable replay → 503 + `Location`, job remains | `transcriptions.py:673-684` → `_StartUnconfirmed` → `653-658` | `test_unreachable_temporal_keeps_upload_job`, URL preservation test |
| Race loser confirms winner's job → replay verdict, one start | `transcriptions.py:595-600` | `test_race_path_confirms_the_winner_s_job` |
| Never deletes winner row/files on replay | only delete in race branch is loser prefix `590`; no delete in replay branches | `test_replay_under_definitive_rejection_keeps_job`, `test_unreachable_temporal_keeps_upload_job`, `test_replay_starts_missing_workflow` |
| Fresh row / confirmed deletion | `transcriptions.py:547-551`, helper re-read `669-671` | `test_replay_refreshes_job_after_concurrent_cancel`, `test_replay_of_job_deleted_during_stream_returns_404` |

#### R6 · Retries never duplicate a workflow
| Promise | Enforced at | Test |
| --- | --- | --- |
| Deterministic workflow ID + `REJECT_DUPLICATE`; second start is rejection/probe-confirmed | `services.py:87-93`, `workers/types.py:27-29`, helper probe `transcriptions.py:687-731` | lost-ack tests (one recorded start, 200 replay); `test_replay_starts_missing_workflow`; fake duplicate guard `tests/fakes/workflows.py:25-29` |

#### Decisions D1–D6
- **D1** (`transcriptions.py:519-536`, lookup before resolve/gate; file still streams `538-543`; fingerprint `552-554`; staging cleanup unchanged): tests as above.
- **D2** four sites all `parsed.engine or existing.engine`; fingerprint format unchanged: drift/conflict tests above.
- **D3** `services.py:51-60, 63-64, 85-97`; fake `tests/fakes/workflows.py:7, 23-24`: `tests/test_services.py` (gap F3).
- **D4** `transcriptions.py:632-637, 661-731`: matrix covered by the R3/R4/R5 tests above.
- **D5** `transcriptions.py:653-658`, handler `619-626`, URL `743-747`; docs `docs/api.md:29,52-54,72`, `docs/architecture.md:87`, `docs/openapi.json:340`: status/code/headers/row tests; message text unpinned (F4).
- **D6** `transcriptions.py:640-650`, only builder in `src/`: `test_replay_starts_missing_workflow` asserts row fields; `test_from_url_accepts_and_defers_the_source` asserts `source_url`/`fetch_wall_timeout_sec`; upload row-vs-request distinction not observable (F5).

### 2. Universal-claim sweep
- **only** definitive rejections delete row/files: `jobs.delete` at `transcriptions.py:620` only; replay/URL map `_StartRejected` to 503+Location, never delete.
- **never** delete on replay: replay branches contain no row/file deletes; race deletes only loser's own fresh prefix (`590`).
- **always** confirm replay: every replay entry calls the helper with `replay=True` (`557`, `600`, `813`, `852`).
- **every** replay/race fingerprint site: all four use `parsed.engine or existing.engine`.
- **both paths** build input from row (D6): only `TranscriptionInput` builder in `src/` is `transcriptions.py:640-650`.
- **before** engine gate (D1): lookup `521-525`; resolve/gate only if `existing is None`; URL lookup `808-814` before gate `815-824`.
- **every other failure propagates unchanged** (D3): only `RPCError` caught; non-definitive re-raised unchanged; non-`RPCError` untouched.

### 3. Observability
- R1 gate skip (fake engine down), R2 drift (real config repo), R3–R6 (real repositories/filesystem store, recording gateway) are observable. `RecordingGateway` classifies at the same seam as `TemporalGateway`; `tests/test_services.py` observes real RPC classification.
- Gaps: D3 uncertain status set partially unobserved (F3); D5 message (F4); D6 row-vs-request origin for uploads (F5); recovered/pre-probe warning logs (F7).

### 4. Reuse and placement
- `services.py`: `DEFINITIVE_START_REJECTIONS`, `WorkflowStartRejected`; none existed; placed at Temporal seam. Good.
- `transcriptions.py`: `_StartRejected`, `_StartUnconfirmed`, `_workflow_input`, `_start_unconfirmed_error`, `_ensure_workflow_started`; no duplicate builder/mapping; existing `transcription_workflow_id`, `_replay`, `not_found`, `job_out` reused. `_ensure_url_started` / `_ensure_started_with_location` / handler except layers overlap (F1).
- `tests/conftest.py`: `lose_start_ack` and `stub_race_lookups` shared; good placement.
- `tests/fakes/workflows.py`: `reject_start` + duplicate-ID guard; no existing fake duplicated.
- `tests/test_services.py`: new module; no existing equivalent.
- Test duplication in `test_api.py`/`test_url_submit.py` (F6).

### 5. Findings

**F1 · Nit · `src/mx_transcription/api/transcriptions.py:556-559, 599-602, 734-747` · Task 3.3 / I14 resolution, D4**
- `_ensure_started_with_location` already maps both `_StartRejected` and `_StartUnconfirmed` to `ApiError(_start_unconfirmed_error)`; handler `try/except (_StartRejected, _StartUnconfirmed)` around it at `556-559` and `599-602` is unreachable dead code. `_ensure_url_started` (`743-747`) is pure pass-through. No current behavioral failure; a future change to mapping would silently activate a second mapping site. Suggest deleting handler try/except blocks and collapsing helpers, passing `replay=True` explicitly at `557`/`600`.

**F2 · Nit · `src/mx_transcription/api/transcriptions` no — `transcriptions.py:669-671` (with `547-560`, `808-814`) · R5, D5**
- `_ensure_workflow_started` returns silently when `latest is None` (and when `latest.status != "queued"`), treating a vanished row as success; upload replay raises 404 only at handler refresh (`549-551`); URL replay has no refresh by id. Failure scenario: row deleted/cancelled/reconciled between handler read/refresh and helper re-read → handler answers 200/202 with stale snapshot, starting nothing instead of 404/current state. Requires a cancel+delete racing the micro-window after handler read. Test: none; `test_replay_of_job_deleted_during_stream_returns_404` deletes before handler refresh. A test deleting/marking between handler `jobs.get` and helper re-read (e.g., wrapping `services.jobs.get` to return `None`/`cancelled` on helper call) would expose stale 200/202.

**F3 · Nit · `tests/test_services.py` (classification param) · D3**
- Uncertain-failure parametrization covers `ALREADY_EXISTS`, `UNAVAILABLE`, `DEADLINE_EXCEEDED`, `UNKNOWN`, `INTERNAL`, `WorkflowAlreadyStartedError`, but omits `RESOURCE_EXHAUSTED`, `DATA_LOSS`, `ABORTED` explicitly listed as uncertain in `notes.md:67-70` (and any other non-listed status, e.g. `CANCELLED`). Adding one to `DEFINITIVE_START_REJECTIONS` would keep suite green while misclassifying an uncertain start and rolling back a live upload. Test: extend parametrize.

**F4 · Nit · `src/mx_transcription/api/transcriptions.py:653-658` · D5**
- D5 requires the 503 message match the URL path's even when no key was sent, but no test asserts `detail` on a 503 response. Changing or branching the message passes suite. Test: assert `detail == "workflow start unconfirmed; retry with the same Idempotency-Key"` in a keyless uncertain test (e.g., `test_start_failure_warnings_name_classification_and_job`).

**F5 · Nit · `tests/test_api.py:553-579` · D6**
- `test_replay_starts_missing_workflow` asserts restarted `TranscriptionInput` carries exactly fields sent in replay request, so it cannot distinguish `_workflow_input(job)` from a request-field builder; reintroducing a second builder stays green. Test: mutate stored row's `language`/`options`/`formats` after submission and then replay with workflow absent; assert `gateway.started[-1]` matches row, not request.

**F6 · Nit · `tests/test_api.py:385,595,597-598` and `tests/test_url_submit.py:204,226,228-229` · Tasks 2.2/2.9 test support**
- `allow_gate` duplicated verbatim in both files; drift setup `lambda current: (current.enabled_engines, "gone-engine")` duplicated four times while `lose_start_ack`/`stub_race_lookups` live in `tests/conftest.py`. Drift/shape changes could miss a copy. Suggest moving `allow_gate` and drift helper into `tests/conftest.py`.

**F7 · Nit · `src/mx_transcription/api/transcriptions.py:678-684, 690-696, 714-720` · Task 3.3**
- Recovered-start warnings (probe finds workflow) and replay pre-probe-failure warning have no assertions; only new-submission unconfirmed/rejected warnings asserted. Deleting those warnings leaves suite green. Test: assert `caplog` on lost-ack submission and unreachable-Temporal replay pre-probe.

**F8 · Nit · `docs/api.md:29` · Task 4.1**
- Table phrase "a 503 without `Location` stored nothing" also reads against `cancel_transcription`'s `503 workflow_unavailable` (`transcriptions.py:908-910`), which has no `Location` and acts on an already-stored job; clarifying "on submission" removes ambiguity.
