# Round 1 · fresh reader · 2026-12-13

(Retyped verbatim from the subagent result; `save-report` only supports the Claude harness.)

## From the Summary

The change lets a client hand the service a media URL (YouTube or any yt-dlp-supported link) instead of uploading a file; a new, network-isolated "fetcher" service running yt-dlp downloads it and the normal prepare → transcribe → finalize flow then runs unchanged, with the fetch step inserted before preparing. It exists now because the `mx-transcription-mcp` integration can't install a downloader on the user's machine, so links don't work at all today (issue #3). The main risk is SSRF — a submitted URL pointing back at internal services — mitigated by an address guard in the fetcher that refuses private/reserved hosts before connecting, strict Docker network isolation, and holding no secret but the fetcher's own key; the one acknowledged gap is a redirect to a private address mid-download.

## From the whole plan

The plan adds URL-based ingestion alongside the existing file-upload path: a new `POST /api/v1/transcriptions/from-url` endpoint, a `fetch_media` workflow activity, and a dedicated `fetchers/yt-dlp/` HTTP service that streams downloaded audio back to the CPU worker. The download happens before the existing `prepare_media` step (a new `downloading` stage), then reuses the unchanged prepare/transcribe/finalize path so results match uploads. Idempotency, byte/duration limits, cancellation, retries, and capability discovery are all extended to cover the URL case, and the feature is gated behind configuration so existing deployments upgrade inertly. The reason is issue #3: an MCP agent cannot install yt-dlp locally, so links are currently dead. The defining design constraint is SSRF safety, achieved by isolating the fetcher onto two networks and guarding every resolved address, plus keeping yt-dlp entirely out of the core via a dependency-isolation test.

## How the existing system works, per this plan

Today `POST /api/v1/transcriptions` accepts only a multipart file upload, so a client given a link must run its own downloader, and an MCP agent cannot. Jobs run a Temporal workflow with stages `preparing → transcribing → finalizing`, on a `transcription-cpu` queue handled by a `cpu-worker`, storing sources under `jobs/<id>/source/…`. Idempotency uses an `Idempotency-Key` whose fingerprint is the upload's SHA-256 plus request options, and there is a byte limit (`MAX_UPLOAD_BYTES`), a duration limit (`MAX_MEDIA_DURATION_SEC`, with an existing `media_too_long` error), and helpers like `BoundedFileWriter` (byte cap + SHA-256 while writing) and `put_file`. Engines are packaged as self-contained sub-projects (e.g. `engines/faster-whisper`), kept out of core dependencies by `tests/test_dependency_isolation.py`, and a `GET /api/v1/capabilities` endpoint advertises what the running stack supports. URL ingestion is currently marked "Not implemented" in `docs/architecture.md`.

## Findings

- Major — Summary: "anything yt-dlp supports" overstates scope; Non-goals/R8 refuse playlists, live streams, authenticated downloads.
- Nit — Summary: submission presented unconditional; D7/R11 gate the endpoint behind config.
- Nit — Summary diagram: "streams bytes → storage" skips the staged-then-commit (staging path + put_file).
- Major — D5 & Risks: the "slice" progress model is used but never defined (no intro that stages map onto a 0.0–1.0 progress axis).
- Major — D1/D2/D6/D8: defer design detail to notes.md#dX; plan not fully understandable alone.
- Major — Assumptions: justifications reference issue #3 text ("as the issue names them") that is not reproduced here.
- Nit — cpu-worker never described.
- Nit — engine's role never explained (packaging precedent).
- Nit — D6: put_file / source_key not defined.
- Nit — D7: "engine-gate error style" undefined.
- Nit — Impact/R11: transcription-cpu queue and SourceOut named but not explained.
- Major — D8 + R8/R9: fetcher→job error code mapping deciding retry vs no-retry lives only in notes.md#d8.
- Major — D1/D2/D6 + R6/R7: fetcher request/response contract deferred to notes; R7's duration-from-header rests on it.
- Major — R11: bundles capabilities block with "OpenAPI matches" half that has no scenario/mechanism.
- Major — D7 vs R3: feature-off 409-style rejection vs 409 idempotency_conflict never distinguished.
- Major — Phases: single phase with 26 tasks and no breakdown (per reviewer: no enumerated mechanism tying What-changes to tasks).
- Nit — R10 vs Assumptions: cancellation cleanup of staging file not explicitly wired.
- Nit — D6 vs What-changes: ambiguous whether activity or API writes source fields.
- Major — Terms+D4+R3: fingerprint fact stated three times in different words.
- Major — Summary+R5+D3+Risks: SSRF control set restated four times.
- Major — R5: one requirement holds three rules (private resolves, schemes, API literal-IP refusal).
- Major — R7: two independent rules (bytes vs duration) with two different codes.
- Major — R3: two rules in one requirement (replay 200; conflict 409).
- Major — Assumptions (byte-cap line): dense, hard to separate staging file from durable store.
- Major — D7: "409-style gating (engine-gate error style)" jargon-dense.
- Nit — D5: slice numbers unreadable without the model (dup of slice term finding).
- Nit — D6: "mirroring what the upload path does in the API" reads contradictory.
- Nit — Summary diagram endpoint path `POST /transcriptions/from-url` inconsistent with `/api/v1/...` elsewhere.

Sections I couldn't paraphrase: none.
