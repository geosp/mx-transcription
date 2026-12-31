# Design review · round 2 · fresh reader · 2026-12-18

Re-typed from the reviewer's result (no transcript source for this harness). Reviewed the
post-round-1 plan.md, notes.md, and the phase file cold, assuming no prior context.

## Read-through

The plan reads cleanly overall: Summary → Why → What changes → Non-goals → Terms →
Requirements → Decisions → Assumptions → Risks → Rollout → Impact → Links → Phases. The
round-1 fixes (probe-authoritative deletion, both-path fingerprint, replay-starts-workflow,
BREAKING flag) are all present and legible. The findings below are framing, contradiction,
and self-containment problems a first-time reader would hit, not structural gaps.

## Findings

### Major

**FR-1 · Summary paragraph 2 states a binary the design does not have.** The Summary says a
definitive rejection "rolls back a new upload submission" full stop, but D4/notes.md#d4 make
the probe authoritative: a rejection rolls back only when the probe finds nothing. The Summary
should say "unless a status probe finds the workflow" and use "unconfirmed start" for the
keep-case, so the headline matches D4.

**FR-2 · Summary risk paragraph omits the data-loss window.** The round-1 risk line named
"kept jobs outliving their usefulness" only. The sharper risk Risks bullet 1 describes — a
misclassified definitive rejection *plus* a failed probe deletes a live job — is absent from
the Summary, so a reader skimming the top underweights the one irreversible outcome.

**FR-3 · D3 "the recording fake shares the one seam" is unexplained.** A fresh reader does not
know what "the seam" or "the recording fake" refer to. The point is that classification lives
in the gateway (and the test fake classifies at the same place), so routes never inspect RPC
statuses; say that plainly.

**FR-4 · Risks names `prepare_media` without gloss.** The race-orphan bullet says the
orphaned workflow "dies at `prepare_media`". A reader who has not read the worker code does
not know what that is or why it matters; the outcome (the workflow fails against the deleted
job) should carry the point.

**FR-5 · Assumptions drift bullet is not self-contained.** It says the admin API "cannot
produce this state" without saying why. A fresh reader needs the reason (the admin API
validates engine names against the installed-engines table) to trust that the test's direct
repository write is the right mechanism.

**FR-6 · Impact contradicts D2 for the URL path.** Impact says `POST /api/v1/transcriptions/from-url`
has "no observable change", but D2 (round-1 fix F2) extended the stored-engine fingerprint to
the URL replay branch, which *is* observable in the drift case. Impact must not claim
"no observable change" for a path D2 changes.

**FR-7 · D6 is absent from What changes.** The single-input-builder decision (D6) has no
bullet in What changes, so the change list does not reflect a decision the plan makes.

**FR-8 · The race-orphan scenario is unreconstructable.** Risks says "a concurrent same-key
rollback can overlap a race-path confirm" without stating the setup (two submissions racing
on a fresh key). A reader cannot reconstruct the interleaving from that sentence.

**FR-9 · Summary's first sentence runs ~55 words.** "Issue #10's P1 section reports two upload
defects … though the start may have landed anyway" is one breath; split it so M1 and M2 each
read as their own clause.

**FR-10 · D4's probe sentence needs a second read.** "a failed probe after a rejection still
concludes rejection" is compressed to the point of ambiguity; the reason (the refusal is
authoritative, a failed probe adds nothing) should be stated.

**FR-11 · D2's "409 invites duplicate jobs" has no causal link.** Saying a 409 on default
drift "invites duplicate jobs" does not tell the reader *why*; the link is that an identical
retry answered 409 pushes the client to submit under a new key, creating a second job.

### Nit

**FR-12 · Terms' "Deterministic workflow ID" does not gloss `REJECT_DUPLICATE`.** The entry
names the reuse policy without saying what it does (refuses a second start for one job).

### Contested (not fixed)

**FR-13 · Phases table shows 0/15 with no task list in the plan.** Contested: tasks live in
the phase file by design (established convention; plan-tool tracks the count and the Phases
table links the phase file). The plan is the decision document, not the task list.

**FR-14 · Impact omits `services.py`; facts repeat across Summary/What changes/Decisions.**
Contested: `services.py` is listed in Impact (Packages bullet) and changed by task 1.1; the
Summary → What changes → Decisions progression is the writing.md structure, and the repetition
is intentional layering, not redundancy.