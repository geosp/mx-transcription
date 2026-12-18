I reviewed plan.md, both phase files and notes.md against the code (`fetchers/yt-dlp/src/mx_fetcher_yt_dlp/{backend,process,server}.py`, `src/mx_transcription/workers/fetch_client.py`, `src/mx_transcription/api/transcriptions.py`, `deploy/docker-compose.yml`) and against the installed yt-dlp source (`fetchers/yt-dlp/.venv/.../yt_dlp/YoutubeDL.py`, `networking/common.py`). I found two Majors and four Nits.

**Points checked that hold up**
- **Root cause:** the plan fixes the cause in both phases. Phase 01 waits for `available_at`. Phase 02 removes the two places where third-party text got into the detail: the `msg[:300]` fallbacks in `backend.py:145-146` and the raw `duration` in `backend.py:273`. That matches notes.md#d7, which says every other detail is already written by the fetcher.
- **Placement:** D7 belongs in `_classify` and D8 in the backend's `opts` (`backend.py:244-260`), and that is where the plan puts them.
- **D8 mechanics:** they are sound. `report_warning`, `to_stderr`, `to_screen`, `write_debug` and `deprecated_feature` all go to `params['logger']` when one is set (`YoutubeDL.py:1014-1027, 1150, 1163, 1179`). `trouble` still raises `DownloadError` after printing (`YoutubeDL.py:1110`). The JS-runtime subprocesses pipe their stderr (`extractor/youtube/jsc/_builtin/deno.py:109`).
- **Failure modes:** phase 02 adds no state, so retries and overlapping runs are not affected.

**Major 1: Phase 02 removes the last record of why a non-HTTP failure happened, and Risks does not mention it**
Where: plan.md › Requirements › R10, Decisions › D8 and D7, Risks; phase 02 tasks 2.1 and 2.2.

What's wrong:
- Today the only place an operator sees why yt-dlp failed on a non-HTTP error (bot check, private video, login wall) is yt-dlp's `ERROR:` line on stderr. That line comes from `trouble` → `to_stderr` (`YoutubeDL.py:1093`). It is printed because `report_error` is not silenced by `quiet`/`no_warnings`.
- D8 discards that line.
- D7 replaces the detail with "a fixed phrase for that code plus the name of the yt-dlp exception type". YouTube raises the same `ExtractorError` for most of these reasons, so after phase 02 the job, the WARNING log and stderr all say only something like `(ExtractorError)`.
- The README's `unavailable` row promises to tell "Removed, private, geo-blocked or login-required media" apart (`fetchers/yt-dlp/README.md:34`). After phase 02 nothing distinguishes them.
- This brings back the problem the plan's own Why describes: "The cause was lost on the way … Finding the 403 took a reproduction inside the container."

R10 also goes beyond the finding it answers. notes.md#d7 says: "The stderr line predates PR #8; the job exposure is new in it." D8's rejected options weigh only the two ways of filtering, not the cost to diagnosis. Risks does not list it.

Fix, any one of:
- Move R10/D8 to its own issue.
- Have D7 map a small fixed set of known yt-dlp reasons (sign-in/bot check, private, geo, age) to fixed phrases. The text is still written by the fetcher, so R9 holds.
- At minimum, add the lost diagnosis to Risks with a mitigation that actually works.

**Major 2: Rollout & rollback was not updated for phase 02 and does not hold for the current deployment**
Where: plan.md › Rollout & rollback, Impact › Data.

What's wrong:
- **Phase 01 is already live.** reviews.md (I20 evidence, task 3.2) says "fetcher and cpu-worker images rebuilt and restarted". So the running fetcher already sends raw yt-dlp text, including redirect URLs, into jobs. Rollout says nothing about this window.
- **"Redeploy the previous images" has nothing to point at.** The image tag is overwritten on every rebuild: `image: mx-transcription/yt-dlp-fetcher:${MX_TRANSCRIPTION_TAG:-local}` (`deploy/docker-compose.yml:237`). After phase 02 is built, the "previous image" is either gone or is phase 01's image, which has the leak.
- **The safe rollback target is main's fetcher.** Assumptions › 2 already shows an old fetcher with a new core is safe. Rollback should say "rebuild the fetcher from `main`".
- **Phase 01 must not ship alone.** Rollout should say phase 01 must not be merged or deployed without phase 02. Until phase 02 lands, the live fetcher could go back to main's build.
- **Stored job errors.** Jobs that failed during the window may already hold redirect URLs in `error.message`, but "Data: none" doesn't consider them. Either say why no cleanup is needed or describe one.
- **Rebuild list.** Phase 02 changes only the fetcher, yet Rollout and phase 02 task 3.2 still say to rebuild and redeploy the cpu worker as well.

**Nits**
- plan.md › D7 and phase 02 task 2.1: "the name of the yt-dlp exception type" doesn't say which exception's type. The top-level one is always `DownloadError` (`YoutubeDL.py:1110`). The `UnsupportedError` in D7's example is the one in `exc_info`, so the plan should say to name that inner one.
- plan.md › R9, first scenario: the plan says the submitted URL's secret stays out of the job, but the job API already returns the full submitted URL as `source.url` (`src/mx_transcription/api/transcriptions.py:225`). The scenario protects only the response and the log. It should say so, so the job claim doesn't overstate the protection.
- plan.md frontmatter: it still says `status: implemented` and `approved: 2026-12-17`. Phase 02 is a draft and the Decision log says "design review due again", so the status looks finished when it isn't.
- phase 02 › Goal: it doesn't mention that R10 deliberately removes yt-dlp's stderr diagnostics. This ties to Major 1; once that is resolved, the Goal should state the trade-off.
