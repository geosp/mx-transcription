# Design review · round 1 · fresh reader · 2026-12-18

Re-typed from the reviewer's result (no transcript source for this harness).

# Plan Review: `2026-12-18-api-idempotency-ambiguous-start/plan.md`

## From the Summary

The plan fixes two upload defects from issue #10's P1 section: (M1) the engine gate runs before the Idempotency-Key lookup, so a retry of an already-accepted request can be rejected with 503/422/409 even though the job exists; and (M2) any workflow-start exception deletes the job row and source files even though the start may have succeeded. The fix looks up the key inside `before_file` before gating (fingerprinting replays against the stored engine) and adds one shared start-confirmation helper: only a definitive Temporal rejection rolls back a new upload submission, while an uncertain failure keeps the job and media and returns 503 with `Location`, matching the URL path. The main stated risk is kept jobs outliving their usefulness, mitigated by `reconcile_job` and by probing workflow status before any deletion.

## From the whole plan

The plan makes `POST /api/v1/transcriptions` retries safe when the transcription engine or Temporal is unavailable. The upload handler will resolve the Idempotency-Key before engine resolution/gating, so replays get their verdict without a failing gate, and replay fingerprints use the engine stored on the job when the request omits it (avoiding 409/503 on default-engine drift). A new shared `_ensure_workflow_started` helper serves both the upload and URL submission paths, classifying start failures via a new `WorkflowStartRejected` exception (raised only for Temporal RPC statuses that guarantee nothing was scheduled) and probing `workflow_status` before concluding: definitive rejection of a new submission still rolls back (today's contract), while any uncertain failure keeps the job row and source media and answers 503 with `Location` — marked **BREAKING** for the documented "nothing was stored" upload contract. Both paths will also build workflow inputs from the stored `JobRecord` via one helper, replays never delete and confirm/restart workflow state, and no retry sequence may duplicate a workflow.

## How the existing system works, per this plan

Today the upload handler resolves and gates the engine in `before_file` (422 unknown/unsupported, 409 disabled, 503 unreachable) *before* looking up the Idempotency-Key, and on any workflow-start exception it deletes the job row and all stored source files. The URL submission path (`from-url`) already does it better: it looks the key up first, keeps the job row on an uncertain start, and answers 503 with a `Location` header via its own `_ensure_url_started` confirmation helper. Idempotency works by storing a sha256 fingerprint of the canonical request on the job row; a repeat request with the same key returns the original job as 200 with `Idempotent-Replayed: true`, and a fingerprint mismatch is 409. A background `reconcile_job` safety net (60 s grace, `workflow_lost`) already handles `queued` jobs whose workflow never started, workflow starts are protected by a deterministic workflow ID and Temporal's `REJECT_DUPLICATE`, and the baseline is green (215 passed, 6 deselected on `main` at 4f64b4f).

## Summary vs plan

1. **Major** — Summary; omits the **BREAKING** flag. "What changes" and R3/D5 mark the uncertain-start 503+`Location` behavior as breaking the documented upload "nothing was stored" contract. The Summary presents it only as parity with the URL path, hiding that it is a public-contract break.
2. **Major** — Summary; omits R5's new behavior. Upload replays now *start a missing workflow* and never delete (confirmed as intended in Risks: "a client replaying a key whose workflow died gets a fresh workflow"). This is an active behavioral change, not just failure-path reclassification, and the Summary doesn't mention it.
3. **Nit** — Summary; omits D6 (both paths build `TranscriptionInput` from the stored `JobRecord`).
4. **Nit** — Summary; gives one "main risk," while Risks lists four (misclassification-deletes-live-job window, replay-triggered fresh workflows, gate skipped on replay, `queued` table growth).

## 4. Sections that couldn't be paraphrased (Blockers)

No findings — every section could be paraphrased. (D4's outcome flow was ambiguous rather than unparaphrasable; see finding 5 below.)

## 5. Project-specific terms used but never explained

- **Nit** — What changes / R5 / Assumptions: "insert-race path" is used repeatedly but never defined; presumably existing URL-path behavior.
- **Nit** — D3: "the recording fake shares the one seam" — the recording fake and "seam" are unexplained.
- **Nit** — D1: "staging cleanup is unchanged" — what staging is, is never said.
- **Nit** — D6: "`create` stored them" — `create` (presumably a service method that persists the job) is never introduced; nor is `JobRecord`'s relationship to the API layer.
- **Nit** — Risks: "since the URL plan" — refers to a separate plan by informal name (only formally cited in Links).
- **Nit** — Risks: "deterministic workflow ID" — named as a mechanism but never described (what it's derived from, how it prevents duplicates).
- **Nit** — D1: "the handler's verdict after the file is hashed" — "verdict" is only implicitly the replay/200-vs-409 decision.

## 6. Places where the parts don't connect

1. **Major** — D4 vs R5: D4's described control flow never produces R5's first outcome. D4 says a replay probes first, and for failures the replay caller "answers 503 with `Location` in both cases and never deletes"; it never says a replay *starts* a missing workflow. But R5 requires "a `queued` job whose workflow is absent ... the workflow is started and the response is 200 replay." The step where the replay path initiates a start (and why its 503 rule doesn't apply then) is missing from the one decision that defines the helper.
2. **Major** — Phases / Rollout: the Phases table promises 15 tasks (0/15) that appear nowhere in the plan, and Rollout refers to "the one contract test this plan rewrites" without naming it. The test-rewrite scope and task breakdown exist only outside this file.
3. **Nit** — D1/D3/D4/D5: each defers "Details" to `notes.md#...` anchors; the plan is not self-contained for a reader without that file (acceptable only if notes.md travels with it).
4. **Nit** — R6: the guarantee "no sequence ... may run two workflows for one job" has its mechanism (deterministic ID + `REJECT_DUPLICATE`) only in Risks, never as a design element in What changes or Decisions, and the interaction between the new replay-starts-workflow behavior and `REJECT_DUPLICATE` is asserted, not explained.

## 7. Readability

- **Nit** — D4: telegraphic arrow notation ("Found → started. Rejected-and-absent → `_StartRejected` (internal). Otherwise → `_StartUnconfirmed`") compressed the failure→caller mapping; had to reread twice.
- **Nit** — D1: the first sentence (~35 words) chains parse → lookup → skip gate → store job → stream file → cleanup unchanged; hard to follow in one pass.
- **Nit** — D4 and D6 state the same rationale twice: "the divergence between the two is the defect class this plan fixes" and "the upload/URL divergence is what let M2 exist on one path only."
- **Nit** — R5: one requirement carries four distinct rules (start a missing workflow, don't restart a running one, 503 when Temporal is unreachable, insert-race behavior); R5 would be cleaner split.
- **Nit** — Assumptions: the "Triggers:" bullet is frontmatter-style metadata, not an assumption; it reads oddly in this section.
- **Nit** — Terms vs R5: "Replay" is defined as 200 with `Idempotent-Replayed: true`, but R5 introduces a 503 replay case, so the defined term is narrower than its usage.