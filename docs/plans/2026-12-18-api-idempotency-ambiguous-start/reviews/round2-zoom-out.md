# Design review · round 2 · zoom out · 2026-12-18

Re-typed from the reviewer's result (no transcript source for this harness). Stepped back from
the line-level fixes to the system the plan changes: the retry lifecycle, the operator's
observability, and the boundaries between the two submission paths.

## Findings

### Major

**ZO-1 · A kept job that `reconcile_job` fails becomes a retry dead-end the plan does not name.**
The plan's M2 fix keeps the job row and media on an uncertain start and tells the client to
"retry with the same Idempotency-Key". But a kept `queued` job whose workflow is truly absent
is failed `workflow_lost` by the existing `reconcile_job` on the next read after the 60 s
grace (`persistence/repositories.py:577-602`). Once failed, `_replay` matches the fingerprint
regardless of status (`transcriptions.py:404`) and returns the *failed* job — a same-key retry
never restarts work, and the key stays pinned to the dead job until the client invents a new
one. The sequence is the natural one for a 503'd client (poll `Location` after recovery →
`failed` → retry the key), it hits exactly the submissions whose workflow never started, and
the URL path has this dead-end today; pre-plan uploads "recovered" only by losing the row
(M2). The plan should state the dead-end and the new-key fallback in D5 and Risks, and note it
is inherited from the URL path's contract rather than introduced here.

### Nit

**ZO-2 · The plan removes the only server-side log of a failed start without a replacement.**
Today a failed start logs `logger.exception` (`transcriptions.py:594`) — the sole trace an
operator has that a submission's workflow did not start. D4's helper and task 3.3's rewrite
classify and map the failure to HTTP but say nothing about logging; as written the
implementation could drop the trace entirely. Both failure outcomes should log a WARNING
naming the classification and the job id.

**ZO-3 · "Clients clean up with `DELETE`" overclaims.** Risks says a kept job's client can
clean up with `DELETE`, but `DELETE` refuses a non-terminal job with 409 `job_active`; it
works only once the job is terminal (e.g. after `reconcile_job` fails it). Qualify the claim.

**ZO-4 · `parsed.engine or existing.engine` now appears at four call sites.** D2's expression
is duplicated across the upload replay branch, the upload race branch, the URL replay branch,
and the URL race branch. Accepted as-is: it is a two-token expression pinned by R2 and the
three tasks that implement it (2.2, 3.2, 3.3); a helper would be over-abstraction for it and
would obscure the per-branch fingerprint computation. Recorded, not changed.

**ZO-5 · The docstring's step 1 ("resolve and gate the engine") misleads for keyed replays.**
Under D1 a keyed replay is looked up *before* the gate, so step 1 is no longer the universal
first step. (Merged with CF-3: task 4.1 updates docstring steps 1-3, not just step 4.)