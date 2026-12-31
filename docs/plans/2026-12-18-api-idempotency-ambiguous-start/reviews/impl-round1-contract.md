# Implementation review round 1 · contract · 2026-12-19

Diff base: `4f64b4f5aef360dce586dd1a9c08650941ec5f91` (working tree, uncommitted changes included).

## Contract review — phase 01 (`4f64b4f` working tree)

### 1. Promise → enforcement → test

| Promise / rule | Enforcing code | Test that fails without it |
| --- | --- | --- |
| **R1** replay skips engine resolution/gate | `api/transcriptions.py:521-535` (key lookup before `resolve_engine`/`gate_submission`) | `tests/test_api.py:283` (`test_replay_while_engine_is_down`) |
| **R1** fresh key still gated | `api/transcriptions.py:527-535` | Existing gate tests (`tests/test_api.py:196`) are keyless — no keyed-fresh gate test (**F3**) |
| **R2/D2** upload normal replay fingerprint uses stored engine | `api/transcriptions.py:548-550` | `tests/test_api.py:300` (`test_replay_after_default_engine_change`) |
| **R2** different fields/file → 409 | `_replay` at `api/transcriptions.py:409-414` + fingerprint mismatch | `tests/test_api.py:300` (file) and `:270` (fields) |
| **D2** race-path and URL fingerprint sites | `api/transcriptions.py:591-593`, `:762`, `:801` | No test exercises drift at any of these three sites (**F2**) |
| **R3** uncertain start keeps row/media, 503 + `Location` | `api/transcriptions.py:657-688`, `:621-622`, `:649-654` | `tests/test_api.py:349`, `:368` |
| **R3** failed probe also keeps | `api/transcriptions.py:681-688` (probe failure swallowed), `unreachable` in fake `tests/fakes/workflows.py:36-39` | `tests/test_api.py:368` (probe fails while `unreachable=True`) |
| **R4** definitive rejection rolls back new upload | `api/services.py:94-96`, `api/transcriptions.py:671-680`, `:615-620` | `tests/test_api.py:391` |
| **R4** rejection + workflow found → 202 | `api/transcriptions.py:672-674` | `tests/test_api.py:403` |
| **R5** replay confirms/starts missing workflow | `api/transcriptions.py:668-669`, replay call sites `:553`, `:596`, `:764`, `:803` | `tests/test_api.py:423`, `:436` |
| **R5** running workflow → no new start | `api/transcriptions.py:668-669` | `tests/test_api.py:323` (retry after lost ack) |
| **R5** unreachable replay keeps row, 503 + `Location` | `api/transcriptions.py:553-555`, `:596-598`, `:691-698` | `tests/test_api.py:368` |
| **R5** replay never deletes (normal/race, upload/URL) | normal replay returns before any delete; race deletes only loser prefix `api/transcriptions.py:586` before reloading winner | Success race `tests/test_api.py:436`; race failure branch untested (**F6**) |
| **R6** no duplicate workflow; lost ack → one start | deterministic ID + `REJECT_DUPLICATE` pre-existing `api/services.py:87-93`; probe `api/transcriptions.py:668-688` | `tests/test_api.py:323` (`len(gateway.started) == 1`) |
| **D1** parse → key lookup in `before_file`, skip gate on hit, staging cleanup unchanged | `api/transcriptions.py:519-536`; `receive_upload` cleanup unchanged | `tests/test_api.py:283`, `:300`, `:270` |
| **D3** gateway classifies only five RPC statuses as definitive | `api/services.py:52-60`, `:94-97` | No test touches `TemporalGateway` (**F1**) |
| **D4** one helper, three outcomes; rejection authoritative on probe failure | `api/transcriptions.py:657-688`; probe-failure branch `:675-680` untested (**F5**) | `tests/test_api.py:349-436` cover the other outcomes |
| **D5** message/Location parity, definitive rollback without `Location` | `api/transcriptions.py:649-654`; rollback `:615-620` | `tests/test_api.py:349`, `:391` |
| **D6** one `_workflow_input` from stored row | `api/transcriptions.py:636-646` (only `TranscriptionInput(` in `src/`) | Replay start tests do not assert input fields; a rebuild from request fields would pass (**F4**) |
| **Task 3.3**: WARNING naming classification + job id | `api/transcriptions.py:675-687` | No caplog test; traceback from old logger.exception dropped (**F7**) |

### 2. Universal claims

- **"Both paths … every replay and race-path fingerprint site"** (`D2`): four sites exist and all use `parsed.engine or existing.engine` (`:548-550`, `:591-593`, `:762`, `:801`); fresh-submission sites still use resolved engine (`:558`, `:767`). No missed site.
- **"Never deletes" for every replay** (`R5`): all four replay branches keep winner row/files; upload race deletes only its own loser prefix (`:586`). New submission rollback (`:615-620`) is the only job-deleting path; `BaseException` cleanup at `:600-602` covers create failures before start.
- **"All start outcomes"** (`D3/D4`): every `start_transcription` in `src/` goes through `_ensure_workflow_started` (`:670`) — direct calls exist only in `services.py:87` and the fake.
- **"On any start failure the helper probes"** (`D4`): probe after every failure (`:672-674`, `:682-684`); replay pre-probe at `:668`. Correct.
- **"Only definitive rejections remove row/files"** (Task 4.1): code is upload-only rollback; URL maps rejection to keep + `Location` (`:691-698`); architecture doc does not qualify this (F9).

### 3. Observability

SQLite `JobRepository` + `FilesystemArtifactStore` observe row/file retention and deletion directly; `RecordingGateway.unreachable` genuinely exercises probe failure. However, the fake bypasses the real gateway classification seam: `reject_start` raises `WorkflowStartRejected` directly (`tests/fakes/workflows.py:23-24`), so the `RPCError` → `WorkflowStartRejected` conversion, the five-status set, and the real `REJECT_DUPLICATE`/`WorkflowAlreadyStartedError` path are unobserved (F1). A stub Temporal client raising `RPCError(..., RPCStatusCode.X, b"")` (or `WorkflowAlreadyStartedError`) would observe it.

### 4. Reuse and placement

- `_workflow_input` is the only `TranscriptionInput` builder in `src/`.
- `_start_unconfirmed_error` consolidates the URL path's prior inline 503 helper; good reuse.
- `_ensure_url_started` correctly becomes a thin wrapper over `_ensure_workflow_started`.
- No existing rejection-classification constant or exception exists.
- Duplications: upload replay except mapping duplicates `_ensure_url_started` (F10); `lose_reply` test helper duplicates `tests/test_url_submit.py` (F11).

## Findings

**F1 — Major · D3 / Task 1.1 · `src/mx_transcription/api/services.py:52-60,94-97`**
`TemporalGateway.start_transcription`'s `RPCError` status classification has no test; all tests inject `WorkflowStartRejected` directly via `RecordingGateway.reject_start` (`tests/fakes/workflows.py:23-24`) or monkeypatch (`tests/test_api.py:408-414`). Failure scenario: someone adds `ALREADY_EXISTS` or `UNAVAILABLE` to `DEFINITIVE_START_REJECTIONS` (or breaks the `except RPCError` conversion); every test stays green, yet a retry hitting `ALREADY_EXISTS` becomes `_StartRejected`, and a new upload deletes the live job row and media (`api/transcriptions.py:615-620`). Expose with a stub client test asserting each of the five statuses raises `WorkflowStartRejected` and `ALREADY_EXISTS`/`UNAVAILABLE`/`DEADLINE_EXCEEDED` propagate unchanged.

**F2 — Major · R2 / D2 · `src/mx_transcription/api/transcriptions.py:591-593,762,801`**
Only the upload normal-replay site is covered by `test_replay_after_default_engine_change` (`tests/test_api.py:300`); the upload race fingerprint and both URL fingerprint sites have no drift test. Failure scenario: default engine moves from A to B; a URL replay or an insert-race loser with an omitted engine computes the fingerprint with the re-resolved default B instead of stored A and returns 409 `idempotency_conflict` instead of a 200 replay — all tests still pass. Expose by drifting the default then exercising URL replay/race and the stubbed race path while asserting the stored engine fingerprint.

**F3 — Nit · R1 Given 2 · `src/mx_transcription/api/transcriptions.py:527-535` / `tests/test_api.py:196`** — Existing gate tests submit without an `Idempotency-Key`; a regression that skips the gate for every keyed request (even a fresh key) would pass all tests; add a keyed fresh-key submit while `fake_engine.down = True` expecting 503 `engine_unavailable`.

**F4 — Nit · D6 · `src/mx_transcription/api/transcriptions.py:636-646` / `tests/test_api.py:423`** — `test_replay_starts_missing_workflow` asserts only `job_id`; if `_ensure_workflow_started` rebuilt the input from request fields/default instead of the stored row, a replay after drift/omitted engine would restart the workflow with the wrong/None engine and the test would still pass; assert the restarted input's engine and `source_url is None` for uploads.

**F5 — Nit · D4 / Assumptions · `src/mx_transcription/api/transcriptions.py:672-680`** — No test combines `reject_start = True` with `unreachable = True` (rejection + failed probe); removing the inner `except Exception` around the probe would turn the documented "refusal is authoritative" outcome into a 500 without failing tests.

**F6 — Nit · R5 · `src/mx_transcription/api/transcriptions.py:591-599`** — The race replay path is only tested on success; no test drives the loser into `_StartRejected`/`_StartUnconfirmed` to pin "never delete" and 503 + `Location` for that branch.

**F7 — Nit · Task 3.3 · `src/mx_transcription/api/transcriptions.py:675-687`** — Warnings name classification and job id, but replace the old `logger.exception` traceback with `%s` of `exc` and no `exc_info`; an unexpected `TypeError` in input building/gateway leaves no stack trace, and no caplog test observes either warning.

**F8 — Nit · D5 / Risks · `docs/api.md:54`** — Upload section says "Retry with the same key to confirm or resume starting that job" without the `workflow_lost` dead-end qualification given for URLs at line 72; after `reconcile_job` fails a kept upload job, the same-key retry returns 200 replay of the failed job and never resumes work.

**F9 — Nit · Task 4.1 · `docs/architecture.md:87`** — "A definitive Temporal rejection removes the row and files (503)" is unqualified although URL submissions map rejection to 503 + `Location` and keep the row/media (`transcriptions.py:691-698,806`); a reader can infer URL jobs are deleted too.

**F10 — Nit · reuse/duplication · `src/mx_transcription/api/transcriptions.py:548-556,591-599` vs `691-698`** — Both upload replay branches repeat the same `_replay` → `_ensure_workflow_started` → map-both-to-`_start_unconfirmed_error` block; a future change to replay mapping could drift between them.

**F11 — Nit · reuse/duplication · `tests/test_api.py:330-336` vs `tests/test_url_submit.py:233-241`** — The `lose_reply` monkeypatch helper is duplicated; a shared fixture/helper would keep the lost-ack setup in one place.
