# impl-review · phase 01 · round 2 · scope lens

Diff: `git -C /home/geo/develop/mx-transcription diff 7b50f16` (working tree, includes round-1 fixes)
Reviewer status: completed. Round-1 fixes briefed as decided; none re-raised.

| ID | Sev | Location | R/D | Scenario |
|----|-----|----------|-----|----------|
| S2-1 | Major | `cpu_activities.py:224-250` | R10, D6 | Same as F2-1: atomic overwrite × retried/zombie attempts leave row sha/size ≠ stored bytes; zombie commit on completed/cancelled job leaves a stray object; concurrency test bakes in the mismatch (`read_bytes(key) in (a,b)`) |
| S2-2 | Major | `fetch_client.py:69-100` used at `cpu_activities.py:148` | R9, D6 | `FetchClient` is a blocking sync `httpx.Client`; entering `fetcher.stream` + reading headers runs on the worker event loop → slow first-byte (yt-dlp extract, bounded only by the fetcher deadline checked in `_stream`) freezes the whole CPU worker (which hosts workflows) and stalls the heartbeat, forcing concurrent same-job attempts (the trigger for S2-1). Engine path proves the async pattern (registry uses `httpx.AsyncBaseTransport`) |
| S2-3 | Nit | `filesystem.py:36` vs `config.py` | M2 | Sweep age hardcoded 6 h but its stated bound is configurable `FETCH_TIMEOUT_SEC`; not wired to it |
| S2-4 | Nit | `cpu_activities.py:86-93` | B1 | Headroom abort-boundary exercised only below the fake's own cap (cap+1); media at core-cap+200 KiB through the abort path not tested |
| S2-5 | Nit | `cpu_activities.py:136,175` | D6 | Pacemaker never `update()`d (byte detail only via set_progress); progress window uses module `HEARTBEAT_INTERVAL_SEC`, ignoring injectable interval |
| S2-6 | Nit | tests | R14 sc2 | URL undeterminable-duration → probe `media_too_long` untested |
| S2-7 | Nit | `types.py:46`, `workflows.py`, `cpu_main.py` | d1 | Wall budget split across API-captured, worker-env, fetcher-env; equal only because compose pins them |
| S2-8 | Nit | `test_workflow.py` M5 test | R9 | Asserts against the policy constant, not literal 3 |

Status: changes-requested — S2-1 and S2-2 must be addressed or explicitly deferred. Cleared at promised scope: fingerprint, failure/persistent-outage attempt counts, slices, compose topology, guard matrix, env_ignore_empty, upload path (R2).
