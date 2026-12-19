# Design review · round 2 · codebase fit · 2026-12-18

Re-typed from the reviewer's result (no transcript source for this harness). Checked the plan
and phase tasks against the actual code on `main` (4f64b4f): `api/transcriptions.py`,
`api/uploads.py`, `api/services.py`, `persistence/repositories.py`, the test suite, and the
docs the plan edits.

## Findings

### Major

**CF-1 · The race-path test (task 2.9) can pass without exercising the race path.** The
upload handler has two pre-insert key lookups today — the post-stream lookup
(`transcriptions.py:531-534`) and the `DuplicateIdempotencyKey` race reload (`transcriptions.py:565`)
— and task 3.1 adds a third inside `before_file`. Task 2.9's stub "misses once", but with
three lookups in the path a single miss can be consumed by the wrong one: if the stub misses
at `before_file` yet still hits the post-stream lookup, the loser takes the *normal* replay
branch, confirms there, and the test asserts one start — green — without the race branch ever
running. Two things must be pinned: (a) task 3.1 must state that `before_file`'s lookup
*replaces* the post-stream lookup at 531-534 (the handler consumes the job stored in
`accepted`, one indexed lookup per keyed submission, as D1's cost line already claims); (b)
task 2.9's stub must miss on *every* pre-insert lookup so the loser actually reaches `create`
and the `DuplicateIdempotencyKey` branch. The start-count assertion also needs `gateway.started`
cleared first, or it counts the winner's earlier start.

### Nit

**CF-2 · "Observable behavior unchanged" overclaims in three places.** Impact, Assumptions,
and task 3.2's verify line each say the change is observable-behavior-neutral, but D2's
stored-engine fingerprint *is* observable in the default-drift case (a replay that pre-fix
answered 409 now answers 200). Qualify each to "apart from D2's drift case".

**CF-3 · Task 4.1 updates only docstring step 4; steps 1-3 describe the old order.** The
module docstring's lifecycle (`transcriptions.py:9-13`) has step 1 (resolve/gate), step 2
(stream), step 3 (lookup), step 4 (start). D1 reorders steps 1 and 3 for keyed replays, so
steps 1-3 go stale too, not just step 4. Task 4.1 and the notes.md docs paragraph must cover
the whole lifecycle, not step 4 alone.

**CF-4 · Links attributes `_ensure_url_started` to the URL plan as if it lives there.** The
Links bullet says the URL plan "produced" the start-confirmation pattern; the pattern lives in
*code* (`_ensure_url_started`, `transcriptions.py:605-636`) and *tests*
(`test_url_submit.py`), which this plan generalizes. Cite the code/tests, not the plan, as
the source a reader should open.

**CF-5 · notes.md#d5 cites `repositories.py:577-603`; `reconcile_job` ends at 602.** Off-by-one
in the citation (verified: `reconcile_job` spans 577-602).

**CF-6 · notes.md#d1 says `before_file` runs with "no file bytes yet"; the first chunk is already staged.**
Verified: `api/uploads.py:188-192` stages the first chunk before invoking `before_file`. The
claim is wrong as written; say "at most the first chunk's bytes are staged".

**CF-7 · Impact lists `tests/test_url_submit.py` but no task modifies it.** Every task that
touches URL behavior (3.2, 3.3) leaves `test_url_submit.py` green; it is a verify-only target.
Mark it "verify-only" in Impact so the change list does not imply an edit.

**CF-8 · Tasks 1.1 and 4.2 specify `uv run mypy src tests`, which fails on pre-existing errors.**
Verified: `uv run mypy` (src only) is clean, but `uv run mypy src tests` reports 28
pre-existing errors in the test tree (e.g. `tests/test_api.py:409: "ArtifactStore" has no
attribute "root"`). The verification commands must be `uv run mypy`, or every phase reports
false failure.