---
status: accepted
date: 2026-12-18
supersedes: null
plan: docs/plans/2026-12-17-yt-dlp-available-at
---

# ADR-0001: Fetcher failure details are written by the fetcher

## Context

The yt-dlp fetcher is the trust boundary between untrusted sites and the core: it runs isolated,
behind an address guard, and returns one stream or one failure. Each failure carries a code and
a free-text `detail`. The detail is logged and shown to API clients in the job's error message.

The text that explains a failure comes from third parties: yt-dlp's exceptions, the libraries
under it, and the sites themselves. That text can hold full URLs, including signed media URLs,
the client's IP in a query, and redirect targets the client never submitted (issue #7, PR #8).
Alternatives:
- Redact URLs and tokens with patterns. Rejected: this misses every form nobody listed, and IPv6.
- Cap the text's length. Rejected: a length limit hides nothing.
- Drop the detail entirely. Rejected: an operator can't tell why a fetch failed.

## Decision

The fetcher writes every failure detail itself, from what it classified. Third-party text may
choose the code but never appears in a response, a fetcher WARNING line or a job error. An HTTP
failure names its status and host, never the URL. A refused address is logged in full and
replaced by fixed text at the server's single error exit. yt-dlp's own messages are logged only
at `LOG_LEVEL=DEBUG`.

## Consequences

- Responses, job errors and the default log are safe to share. The fetcher README documents the
  details, and the plan's notes list every detail the fetcher writes.
- Any new failure path, backend or fetcher must compose its detail from fixed phrases, numbers it
  parsed, exception type names or hosts. Failures after streaming starts must be caught and
  logged the same way, not left to a traceback.
- At INFO, failures yt-dlp reports with one exception type read alike, such as most YouTube
  refusals (`ExtractorError`). Diagnosing them needs `LOG_LEVEL=DEBUG`, whose output can hold URLs
  and is for diagnosis only.
- An unexpected exception (a bug) still prints its traceback. Such crashes are bugs to fix, not
  an accepted channel.
