# Round 2 · codebase fit · 2026-12-13

(Retyped from the subagent result. All plan anchors re-verified correct; no re-raised closed findings.)

## Findings

- Major — task 5.1 / D7: `URL_INGESTION_ENABLED: ${URL_INGESTION_ENABLED:-}` injects an empty string; `Settings` has no `env_ignore_empty` (`config.py:45`), so bool coercion raises `ValidationError` and every service crash-loops on upgrade without the new var — the opposite of the inert-upgrade promise. (Introduced by the round-1 F3 fix.) Fix: `env_ignore_empty=True` in Settings, or keep the var out of `x-app-environment` and let the derived default apply; a `:-false` default would defeat D7.
- Nit — task 4.1/D5: URL-job progress regresses from ~0.05 (downloading) to 0.0 at the opening `preparing` mark (`workflows.py:121`); clients see non-monotonic progress via SSE.
- Nit — plan.md:44/Impact/task 2.3: `source_content_type` is already nullable (`models.py:88`); listing it as becoming nullable is a harmless overstatement.
- Nit — task 4.3: `check_filename` rejects names outside `ALLOWED_EXTENSIONS`, but nothing makes the fetcher emit an allowed extension in `x-filename`; legitimate containers could hard-fail `media_invalid`. State that the fetcher normalizes the extension.

Tasks vs delivers: complete and ordered; all scenarios testable (external-network cases designated smoke/manual); reuse sound; no gaps.
