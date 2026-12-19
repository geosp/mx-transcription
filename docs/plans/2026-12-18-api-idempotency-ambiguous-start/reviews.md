# Reviews · Make submission retries safe when an engine or Temporal is unavailable

## Round 1 · design review · 2026-12-18 · lenses: fresh-reader, codebase-fit, zoom-out · changes-requested

Reports: `reviews/round1-fresh-reader.md`, `reviews/round1-codebase-fit.md`, `reviews/round1-zoom-out.md`.
No Blockers from any lens. Findings consolidated below; IDs are plan-scoped.

| ID | Sev | Lens | Finding | Resolution |
| --- | --- | --- | --- | --- |
| F1 | Major | codebase-fit #1, zoom-out M-1 | Assumptions bullet 1 claims deletion happens only when the probe confirms absence; D4/notes.md#d4 say a failed probe after a definitive rejection still deletes (refusal authoritative). | Fixed: Assumptions reworded to "absent **or the probe itself fails**"; Summary's "probing before any deletion" reworded to "probing workflow state before concluding a start failed". |
| F2 | Major | codebase-fit #2, zoom-out M-2 | R2 is written generally but only the upload path is fixed; the URL replay branch fingerprints against the request-time default before the lookup (`transcriptions.py:697-704`) and keeps the drift defect. Why's "URL path does not have this defect" is half true. | Fixed: D2 extended to both paths (URL replay branch gets `parsed.engine or existing.engine`); task 3.2 updated; Why reworded to "lacks the gate half of this defect but keeps the fingerprint half". |
| F3 | Major | fresh-reader 6.1 | D4 never says a replay *starts* a missing workflow, so its control flow does not produce R5's first outcome. | Fixed: D4 now states "if it is absent, the replay starts it (R5's first outcome)". |
| F4 | Major | fresh-reader Summary #1/#2 | Summary omits the **BREAKING** flag and omits R5's new replay-starts-workflow behavior. | Fixed: Summary paragraph 2 now carries both (still ≤12 lines). |
| F5 | Major | zoom-out M-3 | Task 4.1 misses `docs/architecture.md:87`, which documents the old order ("resolves the engine … only then does it accept the file") and the old rollback ("If Temporal refuses, the row and files are removed (503)"). | Fixed: task 4.1 and notes.md#d5 docs list now include `docs/architecture.md`. |
| F6 | Major | codebase-fit #3, zoom-out N-1 | Task 3.3 spells out the new-submission exception mapping but not the replay/race caller's; `_StartUnconfirmed` could escape as a 500 on upload replays. | Fixed: task 3.3 now states both replay branches map `_StartRejected`/`_StartUnconfirmed` to 503 + `Location` and never delete (D4). |
| F7 | Major | fresh-reader 6.2 | Phases table promises 15 tasks that appear nowhere in the plan; Rollout's "one contract test" is unnamed. | Split: naming fixed (Rollout names `test_workflow_start_failure_rolls_back` → `test_uncertain_start_failure_keeps_job`). Task-visibility contested: tasks live in the phase file by design (established convention; the Phases table links them); the plan is the decision document. |
| F8 | Minor | codebase-fit #4, zoom-out N-2 | Risks overclaims the replay-restart benefit: within Temporal retention `REJECT_DUPLICATE` refuses the restart and the probe finds the closed execution; benefit holds only when truly absent. | Fixed: Risks bullet 2 qualified ("truly absent"; retention case settles through `reconcile_job`, as the URL path does today). |
| F9 | Nit | codebase-fit #5, zoom-out N-3 | R2 scenarios 2 (explicit engine B → 409) and 3 (different file → 409) are pinned by no task. | Fixed: task 2.2 extended to pin all three R2 scenarios. |
| F10 | Nit | codebase-fit #6, zoom-out N-4 | Frontmatter `design_review` and empty `reviews.md` did not reflect round 1. | Fixed: this record; frontmatter set to `changes-requested`, rounds 1. |
| F11 | Nit | codebase-fit #7, zoom-out N-5 | D6's "the values are identical because `create` stored them" is imprecise for `fetch_wall_timeout_sec` (not stored by `create`; dataclass default vs settings, identical only at defaults, unused for uploads). | Fixed: D6 reworded — job fields come from the row; `fetch_wall_timeout_sec` from settings, unused for uploads, equals the dataclass default at default settings. |
| F12 | Nit | zoom-out N-6 | Winner's definitive-rejection rollback can overlap the loser's race-path confirm, orphaning the started workflow (dies at `prepare_media`, job gone) while the loser holds a 200. | Fixed: one Risks line added (narrow, self-limiting, no worse than today); notes.md#d4 race paragraph notes it. |
| F13 | Nit | zoom-out N-7 | `reconcile_job` is pull-only (GET/SSE callers only); "safety net" overclaims for jobs nobody reads, which stay `queued` holding storage. | Fixed: Assumptions and Risks bullets qualified (pull-only; runs when next read or streamed; client `DELETE` remains). |
| F14 | Nit | zoom-out N-8 | The fixed 503 message mentions the Idempotency-Key even for keyless clients. | Accepted, not fixed: parity with the URL path is the stated model (D5, Assumptions); a keyless client still has the `Location`. Diverging the message would recreate the divergence this plan removes. |
| F15 | Nit | zoom-out N-9 | The status probe has no bounded deadline; a half-dead Temporal hangs the submission request. | Fixed by note: inherited from `_ensure_url_started` (`transcriptions.py:628`), not a regression; noted in notes.md#d4; bounding it is out of scope. |
| F16 | Nit | fresh-reader 7 | D4's arrow notation is compressed; readability. | Fixed: D4 rewritten in prose (also resolves F3). |
| F17 | Nit | fresh-reader 7 | D1's first sentence chains six clauses. | Fixed: split into two sentences. |
| F18 | Nit | fresh-reader 7 | D4 and D6 state the same divergence rationale twice. | Fixed: D6's rejection trimmed to "two builders — they would drift again". |
| F19 | Nit | fresh-reader 7 | Terms' "Replay" (200 only) is narrower than R5's 503 replay case. | Fixed: definition extended to include the 503-with-`Location` case. |
| F20 | Nit | fresh-reader 5 | "Insert-race path" used repeatedly, never defined. | Fixed: Terms entry added. |
| F21 | Nit | fresh-reader 5 | "Deterministic workflow ID" named as a mechanism, never described. | Fixed: Terms entry added (`transcription_workflow_id(job_id)`, `workers/types.py:28`). |
| F22 | Nit | fresh-reader 6.4 | R6's guarantee mechanism lives only in Risks, not in What changes/Decisions. | Fixed: What changes gains a line (deterministic ID + `REJECT_DUPLICATE` → rejection the probe confirms). |
| F23 | Nit | fresh-reader 5 | "staging", "seam"/recording fake, "`create`", "verdict", "since the URL plan" unexplained. | Contested: all are defined by context, the code, or notes.md, which travels with the plan; "the URL plan" is formally cited in Links. Left as is. |
| F24 | Nit | fresh-reader 6.3 | Plan not self-contained without notes.md anchors. | Contested: notes.md is the plan's evidence appendix by design (writing.md); Decisions stand alone with pointers. |
| F25 | Nit | fresh-reader 7 | The "Triggers:" bullet in Assumptions reads as metadata. | Contested: writing.md requires listing every trigger and why in Assumptions; kept. |
| F26 | Nit | fresh-reader 7 | R5 carries four distinct rules; would be cleaner split. | Contested: R5 is one rule — a replay never deletes and always confirms; the bullets are its scenarios. Splitting would fragment one guarantee across requirements. |

Round 1 outcome: 6 Majors (F1–F6), 3 Minors (F7 partial, F8), Nits as listed. All accepted findings fixed in place; F7/F23–F26 contested with reasons above. Round 2 (fresh reviewers, all three lenses) to follow per the rigorous profile.

## Round 2 · design review · 2026-12-18 · lenses: fresh-reader, codebase-fit, zoom-out · passed

Reports: `reviews/round2-fresh-reader.md`, `reviews/round2-codebase-fit.md`, `reviews/round2-zoom-out.md`.
Fresh reviewers read the post-round-1 text cold. No Blockers from any lens. Round 2 is the final design round (rigorous profile `round_limit: 2`). IDs are round-scoped (G-prefix) to avoid collision with round 1.

| ID | Sev | Lens | Finding | Resolution |
| --- | --- | --- | --- | --- |
| G1 | Major | fresh-reader FR-1 | Summary states a binary (definitive rejection always rolls back) the design does not have; D4 makes the probe authoritative. | Fixed: Summary paragraph 2 now reads "rolls back … unless a status probe finds the workflow" and uses "unconfirmed start" for the keep-case. |
| G2 | Major | fresh-reader FR-2 | Summary risk paragraph omits the data-loss window (misclassified rejection + failed probe deletes a live job). | Fixed: Summary paragraph 3 now names that window alongside kept-job growth. |
| G3 | Major | fresh-reader FR-3 | D3's "the recording fake shares the one seam" is unexplained to a cold reader. | Fixed: D3 now says "the gateway owns the Temporal contract and the test fake classifies at the same place, so routes never inspect RPC statuses". |
| G4 | Major | fresh-reader FR-4 | Risks names `prepare_media` without gloss; the outcome is lost on the jargon. | Fixed: Risks race bullet now says the orphaned workflow "fails against the deleted job". |
| G5 | Major | fresh-reader FR-5 | Assumptions drift bullet says the admin API "cannot produce this state" without the reason. | Fixed: bullet now states the admin API validates engine names against the installed-engines table. |
| G6 | Major | fresh-reader FR-6 | Impact claims `from-url` has "no observable change", contradicting D2's URL fingerprint fix. | Fixed: Impact now says "observable only in D2's drift case". |
| G7 | Major | fresh-reader FR-7 | D6 (single input builder) has no bullet in What changes. | Fixed: What changes gains a workflow-input bullet. |
| G8 | Major | fresh-reader FR-8 | The race-orphan scenario is unreconstructable (no setup stated). | Fixed: Risks race bullet now states "two submissions can race on a fresh key"; R5 scenario 4 reworded to match. |
| G9 | Major | fresh-reader FR-9 | Summary's first sentence runs ~55 words. | Fixed: split so M1 and M2 read as separate clauses. |
| G10 | Major | fresh-reader FR-10 | D4's "a failed probe … still concludes rejection" is ambiguous. | Fixed: now "a failed probe after a rejection leaves the rejection standing (the refusal is authoritative)". |
| G11 | Major | fresh-reader FR-11 | D2's "409 invites duplicate jobs" has no causal link. | Fixed: now "the retry was identical; a 409 pushes the client to a duplicate job under a new key". |
| G12 | Nit | fresh-reader FR-12 | Terms' "Deterministic workflow ID" does not gloss `REJECT_DUPLICATE`. | Fixed: entry now says `REJECT_DUPLICATE` refuses a second start for one job. |
| G13 | Contest | fresh-reader FR-13 | Phases table shows 0/15 with no task list in the plan. | Contested: tasks live in the phase file by design (convention; plan-tool tracks the count, the Phases table links the file). The plan is the decision document. |
| G14 | Contest | fresh-reader FR-14 | Impact omits `services.py`; facts repeat across Summary/What changes/Decisions. | Contested: `services.py` is in Impact (Packages) and changed by task 1.1; the Summary → What changes → Decisions layering is the writing.md structure. |
| G15 | Major | codebase-fit CF-1 | The race-path test (2.9) can pass without exercising the race branch: three pre-insert lookups exist, "miss once" can be consumed by the wrong one. | Fixed: task 3.1 states `before_file`'s lookup *replaces* the post-stream lookup at `transcriptions.py:531-534`; task 2.9's stub must miss on *every* pre-insert lookup and clear `gateway.started` first; notes.md#d4/#tests updated. |
| G16 | Nit | codebase-fit CF-2 | "Observable behavior unchanged" overclaims in Impact/Assumptions/task 3.2 (D2's drift case is observable). | Fixed: all three qualified "apart from D2's drift case". |
| G17 | Nit | codebase-fit CF-3 | Task 4.1 updates only docstring step 4; steps 1-3 describe the old gate → stream → lookup order. | Fixed: task 4.1 and notes.md docs paragraph now cover steps 1-3 (also resolves ZO-5). |
| G18 | Nit | codebase-fit CF-4 | Links attributes `_ensure_url_started` to the URL plan rather than the code/tests it lives in. | Fixed: Links bullet now cites the code (`transcriptions.py:605-636`) and tests (`test_url_submit.py`). |
| G19 | Nit | codebase-fit CF-5 | notes.md#d5 cites `repositories.py:577-603`; `reconcile_job` ends at 602. | Fixed: citation corrected to 577-602. |
| G20 | Nit | codebase-fit CF-6 | notes.md#d1 says `before_file` runs with "no file bytes yet"; the first chunk is staged. | Fixed: now "at most the first chunk's bytes are staged (`uploads.py:188-192`)". |
| G21 | Nit | codebase-fit CF-7 | Impact lists `tests/test_url_submit.py` but no task modifies it. | Fixed: Impact marks it "verify-only". |
| G22 | Nit | codebase-fit CF-8 | Tasks 1.1/4.2 specify `uv run mypy src tests`, which fails on 28 pre-existing test-tree errors. | Fixed: both now use `uv run mypy` (verified: src-only is clean). |
| G23 | Major | zoom-out ZO-1 | A kept job `reconcile_job` fails (`workflow_lost`) becomes a retry dead-end the plan does not name; same-key retry returns the failed job. | Fixed: D5 sentence + Risks bullet + notes.md#d5 sequence state the dead-end, the new-key fallback, and that it is inherited from the URL path. |
| G24 | Nit | zoom-out ZO-2 | The plan removes the only server-side log of a failed start (`logger.exception`, `transcriptions.py:594`) without a replacement. | Fixed: task 3.3 and notes.md#d4 require a WARNING naming the classification and job id on both failure outcomes. |
| G25 | Nit | zoom-out ZO-3 | "Clients clean up with `DELETE`" overclaims; `DELETE` refuses a non-terminal job (409 `job_active`). | Fixed: Risks now says `DELETE` works only once the job is terminal. |
| G26 | Nit | zoom-out ZO-4 | `parsed.engine or existing.engine` now appears at four call sites. | Accepted, not fixed: a two-token expression pinned by R2 and tasks 2.2/3.2/3.3; a helper would be over-abstraction and obscure per-branch fingerprinting. |
| G27 | Nit | zoom-out ZO-5 | Docstring step 1 ("resolve and gate") misleads for keyed replays. | Fixed: merged with G17 — task 4.1 updates steps 1-3. |

Round 2 outcome: 13 Majors (G1–G11, G15, G23), 12 Nits, 2 contests (G13, G14). All accepted findings fixed in place; G13/G14 contested and G26 accepted with reasons above. No Blockers and no unresolved Majors remain, and round 2 is the final design round — design review status set to **passed**.

## 2026-12-18 · approved · plan

The approve gate PASSed with the design review passed (r2) and no open Blocker or Major. The plan is approved; phase 01 is approved with it because its `design_review.status` is `passed`. No waiver.
## 2026-12-19 · impl-review · phase 01 · round 1 · changes-requested
Diff base: `4f64b4f5aef360dce586dd1a9c08650941ec5f91` (working tree, uncommitted changes included).
Reviewers: contract ✅ · failure and retry ✅ · scope and composition ✅
Lenses run: all three (review profile `none`, risk `rigorous` → `full`).

| ID | Sev | Lens | Finding | Resolution |
| --- | --- | --- | --- | --- |
| I1 | Major | contract, failure, scope | `TemporalGateway.start_transcription` RPC-status classification (D3) is bypassed by every test; a change to `DEFINITIVE_START_REJECTIONS` or the `RPCError` conversion would stay green while deleting live jobs on uncertain statuses or keeping rejected ones. | fixed: `tests/test_services.py::test_temporal_gateway_raises_rejected_for_definitive_statuses` and `test_temporal_gateway_propagates_uncertain_failures_unchanged`. |
| I2 | Major | contract, scope | D2's stored-engine fingerprint has no drift test on the URL replay, URL race, or upload race sites; regressions there would pass the suite and turn identical retries into 409 after a default-engine move. | fixed: drift tests in `tests/test_api.py::test_race_path_confirms_the_winner_s_job`, `tests/test_url_submit.py::test_url_replay_after_default_engine_change`, and `test_url_race_path_confirms_winner_after_default_engine_change`. |
| I3 | Major | failure, scope | Upload replay reuses the pre-stream `existing` snapshot; a concurrent cancel/reconcile/delete while the file streams can return a stale 200 body and start a workflow for a terminal or deleted job (contradicts R5/D5). | fixed: upload replay refreshes the stored row and `_ensure_workflow_started` re-reads it; pinned by `test_replay_refreshes_job_after_concurrent_cancel` and `test_replay_of_job_deleted_during_stream_returns_404` in `tests/test_api.py`. |
| I4 | Major | failure | Definitive-rejection rollback is two sequential non-atomic deletes and is one-shot: a crash/error between `jobs.delete` and `store.delete_prefix` can orphan a file or leave a row whose same-key retry never retries rollback. | contested: the two-step rollback is pre-existing and unchanged; R4 preserves today's contract, Non-goals exclude issue #10 persistence findings, and a storage failure during deletion is an operational fault not introduced here. |
| I5 | Major | scope | R1's "fresh keyed request still hits the engine gate" has no test; skipping the gate for any request with an `Idempotency-Key` would pass the suite. | fixed: `tests/test_api.py::test_fresh_keyed_submission_is_still_gated`. |
| I6 | Major | scope, contract | D4 matrix branches are untested: replay under definitive rejection (absent/probe-failed), and new-upload rejection with a failed probe; a replay mapping rejection to rollback or a 500 would pass. | fixed: `tests/test_api.py::test_replay_under_definitive_rejection_keeps_job` and `test_definitive_rejection_with_failed_probe_rolls_back_new_upload`. |
| I7 | Nit | contract | `test_replay_starts_missing_workflow` asserts only the job id, not that `_workflow_input` built the restarted workflow from the stored row (D6: stored engine, `source_url is None`). | fixed: `test_replay_starts_missing_workflow` asserts the restarted input uses the stored row's engine, language, options, formats and `source_url is None`. |
| I8 | Nit | contract, failure, scope | Start-failure warnings omit the traceback that the removed `logger.exception` emitted, and recovered start exceptions (probe finds the workflow) log nothing. | fixed: start-failure warnings include `exc_info` tracebacks and recovered exceptions also log; pinned by `test_start_failure_warnings_name_classification_and_job`. |
| I9 | Nit | scope | Replay pre-probe sits inside the start `try`; a pre-probe exception is treated as a start failure and triggers a second status probe, doubling the deadline and mislogging "start unconfirmed". | fixed: the replay pre-probe runs outside the start `try` and maps its own failure directly to `_StartUnconfirmed` (one probe, no mislogged start). |
| I10 | Nit | contract, failure, scope | Docs: upload section omits the `workflow_lost` pinned-key dead-end; the error table omits keyless `Location` polling; architecture's "definitive rejection removes row and files" is unqualified though URL submissions keep them. | fixed: `docs/api.md` error table and upload section, and `docs/architecture.md` Submit step clarified. |
| I11 | Nit | scope | Race-path test covers only winner-workflow-absent → start, not winner-workflow-running → no second start. | fixed: `tests/test_api.py::test_race_path_does_not_restart_running_workflow`. |
| I12 | Nit | scope | Rejection-with-workflow-present test does not assert the stored source file remains. | fixed: `test_definitive_rejection_with_workflow_present_returns_202` asserts the stored source file remains. |
| I13 | Nit | contract, failure, scope | `RecordingGateway` lacks deterministic workflow-ID/`REJECT_DUPLICATE` semantics, so the fake cannot distinguish one workflow from duplicate starts. | fixed: `RecordingGateway` rejects duplicate workflow IDs; race tests cover absent and running workflow branches. |
| I14 | Nit | contract, scope | Upload replay branches duplicate `_ensure_url_started`'s `_replay` → confirm → map-both-to-`_start_unconfirmed_error` block; future drift between copies is possible. | fixed: shared `_ensure_started_with_location` used by upload replay branches and the URL wrapper. |
| I15 | Nit | contract | `lose_reply` monkeypatch helper duplicates the one in `tests/test_url_submit.py`. | fixed: `lose_start_ack` helper in `tests/conftest.py` used by both lost-acknowledgement tests. |

## 2026-12-19 · impl-review · phase 01 · round 2 · changes-requested
Diff base: `4f64b4f5aef360dce586dd1a9c08650941ec5f91` (working tree, uncommitted changes included).
Reviewers: contract ✅ · failure and retry ✅ · scope and composition ✅ (fresh; I4 briefed as contested).
Lenses run: all three (review profile `none`, risk `rigorous` → `full`; round 2 of 2).
Remediation: both Majors and the fixable Nits were fixed after this round; tests pin each; no Blocker or Major remains open, so `impl_review.status` is `passed` per Step 6.

| ID | Sev | Lens | Finding | Resolution |
| --- | --- | --- | --- | --- |
| J1 | Major | failure | Residual cancel/reconcile window between the helper's row re-read and the start: a replay probe that hangs allows cancel to mark the job terminal, then the helper starts a workflow from the stale snapshot. | fixed: `_ensure_workflow_started` re-reads the row after the replay probe immediately before starting; `tests/test_api.py::test_replay_honors_cancel_during_probe`. |
| J2 | Major | scope, contract, failure | A vanished/deleted job is treated as a successful start, and replay responses are built before confirmation, so cancel/delete after the refresh returns 200/202 with a stale or deleted job body. | fixed: the helper returns the refreshed `JobRecord`, re-reads after probe, and `_get_job` raises 404 when vanished; replay bodies are built from the confirmed row; pinned by `test_replay_honors_cancel_during_probe`, `test_replay_returns_404_when_job_deleted_during_probe`, `test_new_upload_returns_404_when_job_vanishes_before_start`. |
| J3 | Nit | contract, scope | Handler `except (_StartRejected, _StartUnconfirmed)` blocks duplicated the mapping already done by `_ensure_started_with_location` (dead code); helper layering overlapped. | fixed: handler duplicate catches removed; shared `_ensure_started_with_location`; `_ensure_url_started` remains the named URL wrapper per task 3.2; upload calls pass `replay=True` explicitly. |
| J4 | Nit | contract | Uncertain-status parametrization omitted `RESOURCE_EXHAUSTED`, `ABORTED`, `CANCELLED`, `DATA_LOSS` from D3's uncertain set. | fixed: added to `tests/test_services.py` params. |
| J5 | Nit | contract | D5's 503 message was unpinned; branching on key presence would pass the suite. | fixed: `test_start_failure_warnings_name_classification_and_job` asserts the exact keyless `detail`. |
| J6 | Nit | contract | `test_replay_starts_missing_workflow` could not distinguish row-built input from request-built input (D6). | fixed: stored row is mutated (`language`, `options`, `formats`) and the restarted input is asserted against the row. |
| J7 | Nit | contract | Test drift setup and `allow_gate` duplicated across API/URL tests. | fixed: `tests/conftest.py` provides `drift_default_engine` and `allow_any_gate`; both files use them. |
| J8 | Nit | contract | Recovered-start warnings and replay pre-probe warning had no assertions. | fixed: caplog assertions added to lost-ack recovery and unreachable replay pre-probe tests. |
| J9 | Nit | contract, failure, scope | Docs overstated definitive-rejection rollback and called all 503-without-`Location` responses "stored nothing"; `cancel`'s 503 shares the code. | fixed: `docs/api.md` says "stored nothing on submission"; `docs/architecture.md` and module docstring distinguish new upload vs replay/URL rejection and keep behavior. |
| J10 | Nit | scope | URL replay under start rejection/probe failure lacked an explicit test. | fixed: `tests/test_url_submit.py::test_url_replay_under_definitive_rejection_keeps_job`; URL probe failure covered by `test_from_url_preserves_reservation_when_temporal_is_down` and shared helper tests. |
| J11 | Nit | scope | Uncertain start that landed + failed probe was untested. | fixed: `tests/test_api.py::test_lost_start_ack_with_failed_probe_keeps_job` (kept with Location; restored Temporal → 200, one start). |
| J12 | Nit | scope | Race overlap where the loser starts the winner's workflow before the winner's start hits duplicate was not driven by a test. | accepted: the probe/duplicate path is shared and covered by lost-ack and rejection-with-workflow tests; the interleaving is a narrow race in that same path. |
| J13 | Nit | scope | Validation precedes key lookup, so malformed retry fields return 422 rather than 409. | accepted: D1 orders `parse_fields` before the key lookup; invalid retry fields are 422 by design. |
| J14 | Nit | failure, scope | Replay pre-probe failure was logged as a start failure although no start was attempted. | fixed: message now says `replay probe failed before start`; asserted in `test_unreachable_temporal_keeps_upload_job`. |
| J15 | Nit | failure | New `jobs.get` refresh/re-read DB errors escape as 500 without `Location` after row/source persisted. | accepted: transient storage fault outside the plan's contract; keyed retry recovers and errors propagate like other repository failures. |
| J16 | Nit | failure | Pre-existing ordering/fault nits: `artifacts.put` failure before start, `store.put_file` before create, ambiguous create rollback, `CancelledError` safe-keep, race winner rollback, race loser prefix delete. | accepted: pre-existing orderings/safe keep; same operational class as contested I4 and outside issue #10's P1 scope. |
| J17 | Nit | failure | Any non-`None` workflow status counts as landed, including closed/failed workflows for a still-queued job. | accepted per plan Risks bullet 2 (`reconcile_job` is the pull-only safety net within Temporal retention). |
| J18 | Nit | failure | URL replay checks `url_ingestion_ready` before key lookup, so a later fetcher disable turns a replay into 409. | accepted: pre-existing URL behavior outside R1's upload scope (R1 targets upload replay); no change requested. |

## 2026-12-19 · independent implementation review · phase 01 · F1/F2 · changes-requested

Reviewed commit `aade524a01edc7dbeb879b676428162ae400b824`. Independent review found two remaining findings against the existing plan; both were revalidated against the current code before remediation.

| ID | Sev | Finding | Resolution |
| --- | --- | --- | --- |
| F1 | High | The upload handler deleted the job row and source media after a definitive start rejection, though a concurrent keyed replay could start the same workflow; `_probe_failed_start` also conflated a failed status probe with confirmed absence. `test_definitive_rejection_with_failed_probe_rolls_back_new_upload` encoded the unsafe expectation. | fixed: R4/D4/D5/D7 updated; no failed start deletes state; failed probe is unresolved (`_StartUnconfirmed`), confirmed rejection is `_StartRejected` + probe-confirmed absence; both map to 503 + `Location`. Tests: `test_definitive_rejection_keeps_new_upload`, `test_definitive_rejection_with_failed_probe_keeps_new_upload`, `test_concurrent_new_upload_and_keyed_replay_keep_job_and_single_workflow`, `test_replay_start_after_other_attempt_observes_absence_keeps_job`, `test_url_definitive_rejection_keeps_new_job`, `test_url_concurrent_submission_and_replay_keep_job_and_single_workflow`. |
| F2 | Medium | Cancellation could mark a queued job cancelled after the helper's final read but before the workflow start; the workflow ignored the boolean result of the initial running-state mark and could continue media processing. `cancel_requested` was not consulted at startup. | fixed: R7/D8 updated; `mark(..., "running")` refuses a queued `cancel_requested` startup and terminal/deleted rows; `_mark_running` stops the workflow before the next activity on refusal; CPU media activities refuse terminal/missing jobs. Tests: repository/PostgreSQL guard test, `test_media_activities_refuse_terminal_jobs`, `test_cancellation_between_read_and_workflow_start_stops_before_media`, `test_late_workflow_start_against_cancelled_or_deleted_job_stops_before_media`, `test_refused_later_running_mark_stops_before_remaining_work` (upload and URL). |

## 2026-12-19 · impl-review · phase 01 · round 3 · changes-requested
Diff base: `4f64b4f5aef360dce586dd1a9c08650941ec5f91` (working tree, uncommitted changes included).
Reviewers: contract ✅ · failure and retry ✅ · scope and composition ✅ (fresh review lenses).
Lenses run: all three (review profile `none`, risk `rigorous` → `full`).

| ID | Sev | Lens | Finding | Resolution |
| --- | --- | --- | --- | --- |
| R3-1 | Major | contract | `RecordingGateway.start_transcription` raised duplicate before recording an attempt, so tests could not detect a replay issuing a duplicate start RPC; removing the replay pre-probe branch stayed green. | fixed: `start_attempts` recorded before checks; assertions in `test_idempotency`, replay/drift/lost-ack/race tests; duplicate guard test `test_recording_gateway_rejects_duplicate_workflow`. |
| R3-2 | Nit | contract | New repository predicate only tested on SQLite. | fixed: `run_running_mark_rejects_cancelled_and_missing_jobs` mirrored in `tests/test_postgres.py`. |
| R3-3 | Nit | contract | `_ensure_url_started` duplicated `_ensure_started_with_location`. | fixed: wrapper removed; upload and URL share the one helper. |
| R3-4 | Nit | contract | CPU `_active_job` duplicates STT terminal check. | accepted: different activity/error boundaries; both rules independently enforce terminal/missing refusal. |
| R3-5 | Nit | contract, scope | URL variants of rejection-with-workflow-present, replay probe failure, competing starts, and observed-absence replay lacked direct tests. | fixed: URL rejection-present, unreachable replay, concurrent start, absence-then-replay tests added. |
| R3-6 | Nit | contract | Helper docstring claimed a second re-read before every start. | fixed: wording now says re-read before status and after replay probe. |
| R3-7 | Nit | contract, failure, scope | Docs claimed cancel 503 left the job unchanged. | fixed: docs now note `cancel_requested` may already be set. |
| R3-8 | Nit | contract | `_replay` re-checked the fingerprint after callers pre-checked. | fixed: fingerprint check remains at each caller before confirmation; `_replay` only builds the response. |
| R3-9 | Nit | contract | Phase task wording about changed tests was stale. | fixed: task 4.2 updated. |
| R3-10 | Nit | scope | Refusing all running marks on `cancel_requested` could clean up a committed URL source when the preparing mark was refused after fetch. | fixed: guard only refuses queued-to-running startup; later running marks keep prior behavior; repository test asserts running mark after cancel request is allowed. |
| R3-11 | Nit | scope | CPU activity terminal refusal was tested only for cancelled jobs. | fixed: parametrized over cancelled/failed/complete/deleted for all three media activities with exact refusal messages. |
| R3-12 | Nit | scope | `workflow_lost` replay dead-end lacked an API test. | fixed: `test_replay_of_failed_kept_job_returns_failed_without_start`. |

## 2026-12-19 · impl-review · phase 01 · round 4 · contract follow-up · changes-requested
Reviewer: contract ✅. Diff base: `4f64b4f5aef360dce586dd1a9c08650941ec5f91` (working tree).

| ID | Sev | Lens | Finding | Resolution |
| --- | --- | --- | --- | --- |
| R4-1 | Major | contract | Terminal-job activity test only checked error type; reverting `_active_job` on `prepare_media`/`finalize_transcript` still passed because other missing-input errors share `internal_error`. | fixed: assert exact `job <id> is no longer active` / `no longer exists` messages for all three activities across cancelled/failed/complete/deleted. |
| R4-2 | Nit | contract | Only initial running-mark refusal tested. | fixed: `test_refused_later_running_mark_stops_before_remaining_work` (upload and URL). |
| R4-3 | Nit | contract | R1 "without resolving" untested. | fixed: `test_replay_does_not_resolve_engine`. |
| R4-4 | Nit | contract | Stored engine immutability not asserted in drift tests. | fixed: normal and race drift tests assert replayed and stored engine. |
| R4-5 | Nit | contract | Queued `cancel_requested` replay early return untested. | fixed: `test_replay_of_cancel_requested_queued_job_does_not_start`. |
| R4-6 | Nit | contract | Replay start failure whose probe finds workflow (200 replay) untested. | fixed: `test_replay_start_failure_with_workflow_present_returns_200`. |
| R4-7 | Nit | contract | Settings `fetch_wall_timeout_sec` propagation untested. | fixed: `test_url_workflow_input_uses_settings_fetch_timeout`. |
| R4-8 | Nit | contract | Docs omitted that rejection-with-workflow returns 202. | fixed: module docstring, route descriptions, `docs/api.md`, `docs/architecture.md` qualify confirmed rejection; OpenAPI regenerated. |
| R4-9 | Nit | contract | Duplicated test-local start helpers/hardcoded workflow ids. | fixed: shared `transcription_workflow_id` used in new tests; remaining local helper duplication accepted as test-local orchestration. |
| R4-10 | Nit | contract | Duplicated error-construction helpers. | fixed: merged into `_start_failure_error`. |
| R4-11 | Nit | contract | Fake duplicate workflow-ID guard never exercised. | fixed: `test_recording_gateway_rejects_duplicate_workflow`. |

## 2026-12-19 · impl-review · phase 01 · round 5 · passed
Diff base: `4f64b4f5aef360dce586dd1a9c08650941ec5f91` (working tree, uncommitted changes included).
Reviewers: contract ✅ · failure and retry ✅ · scope and composition ✅ (fresh).
Lenses run: all three (review profile `none`, risk `rigorous` → `full`).
Reports: `reviews/impl-round5-contract.md`, `reviews/impl-round5-failure.md`, `reviews/impl-round5-scope.md`.

| ID | Sev | Lens | Finding | Resolution |
| --- | --- | --- | --- | --- |
| R5-1 | Nit | contract | Test-local `competing_start`/`reject_after_landing` closures duplicated across API/URL tests and differ in attempt recording. | accepted: test-local orchestration around the shared `RecordingGateway` seam; no production code impact. |
| R5-2 | Nit | scope | Real-Temporal duplicate replay via `TemporalGateway`/`REJECT_DUPLICATE` not driven end-to-end. | accepted: RPC classification unit tests, fake duplicate guard, helper probe, and real-Temporal workflow race tests cover the path. |
| R5-3 | Nit | failure, scope | Failed-start branches and replay probe-failure branch did not refresh a row deleted/terminated during probe; 503 could carry stale `Location`. | fixed: `_refresh_start_outcome` re-reads after probe failures and failed-start probes; tests `test_failed_start_replay_returns_404_when_job_deleted_during_probe`, `test_replay_failed_start_returns_refreshed_terminal_job`, `test_replay_probe_failure_refreshes_cancelled_or_deleted_job`. |
| R5-4 | Nit | failure | `mark_job` refusal log mislabeled queued `cancel_requested` refusals as gone/finished. | fixed: log now names gone, finished, or cancellation requested; pinned by `test_mark_job_logs_cancel_requested_refusal`. |
| R5-5 | Nit | scope | URL absence-then-replay and stored-row restart field coverage missing. | fixed: `test_url_replay_start_after_other_attempt_observes_absence_keeps_job` and `test_url_replay_starts_missing_workflow_from_stored_row`. |

Round 5 outcome: no Blocker or Major open; all fixable Nits resolved and accepted Nits stated with reasons. `impl_review.status` remains `passed`.
