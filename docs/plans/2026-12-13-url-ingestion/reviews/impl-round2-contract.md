# impl-review · phase 01 · round 2 · contract lens

Diff: `git -C /home/geo/develop/mx-transcription diff 7b50f16` (working tree, includes round-1 fixes)
Reviewer status: completed. Round-1 findings briefed as decided; none re-raised.

| ID | Sev | Location | R/D | Finding |
|----|-----|----------|-----|---------|
| C2-1 | Major | `fetchers/yt-dlp/.../backend.py:132-154` | R8 | `noplaylist: True` makes yt-dlp return the first playlist entry, so the `_type=="playlist"` refusal branch may never fire; untested, env-dependent |
| C2-2 | Major | `fetchers/yt-dlp/.../backend.py:21-25,104,159-166` | d1, R8 | `ALLOWED_EXTENSIONS` is dead/unused, "kept in sync by tests" comment is false, `_select_format` never maps containers to the core allowlist; a legit container the core disallows → `media_invalid` |
| C2-3 | Nit | `fetchers/yt-dlp/README.md:44-48` | R5 | README names `guard.guarded_create_connection`; actual control is `install_guard()` patching `socket.socket.connect`/`connect_ex` |
| C2-4 | Nit | `fetchers/yt-dlp/Dockerfile:11-15` | Risks | Deno pulled from `releases/latest` (unpinned) → non-reproducible image |
| C2-5 | Nit | `cpu_activities.py:155-160` + probe | R14 sc2 | URL undeterminable-duration → `prepare_media` probe `media_too_long` untested on the URL path |
| C2-6 | Nit | `workflows.py:61-66,121-131` | D6 | `FETCH_RETRY_SLACK_SEC`/`HEARTBEAT_TIMEOUT` wiring not pinned by a test |
| C2-7 | Nit | `cpu_activities.py:204-250` | R10 | Commit-window (cancel inside the shielded commit → object+key committed, job later cancelled) accepted by D6 but untested beyond the "it does commit" case |

Reuse/placement: fetch commit reuses BoundedFileWriter/sniff/registry-injection/idempotency machinery correctly. Status: changes requested (non-blocking); C2-1/C2-2 need addressing or explicit disposition.
