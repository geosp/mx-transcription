# impl-review · phase 01 · round 2 · failure lens

Diff: `git -C /home/geo/develop/mx-transcription diff 7b50f16` (working tree, includes round-1 fixes)
Reviewer status: completed. Round-1 fixes not re-raised; byte-cap headroom + boot sweep explicitly cleared.

| ID | Sev | Location | R/D | Scenario → wrong outcome |
|----|-----|----------|-----|--------------------------|
| F2-1 | Major | `cpu_activities.py:224-250`, `keys.py:67-75`, `filesystem.py:80-89` | D6, R7, R10 | Heartbeat-timeout zombie attempt B overwrites the one deterministic `source/media` object (os.replace) + `set_source`/artifact after the workflow already advanced; a complete job whose stored bytes ≠ recorded sha/size/artifact, audio+`media.source` from a third attempt. Concurrency test only checks resolvability, not row↔object equality |
| F2-2 | Nit | `cpu_activities.py:234` | D6, R10 | `_record_source` discards `set_source`'s bool; if the job left active (reconcile+delete race), object already moved, `set_source` no-ops, `artifacts.put` FK-errors or writes an artifact for a null-source row → committed-but-unrecorded object |

Cleared: byte-cap headroom leak (no; core trips before writing the crossing chunk), boot sweep on shared volume (mtime-guarded, safe), sequential retry/resume convergence (converges, no divergence). Status: changes-requested — one Major (F2-1).
