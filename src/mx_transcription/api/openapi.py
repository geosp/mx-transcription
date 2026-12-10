"""Export the implemented API contract to `docs/openapi.json`.

    uv run python -m mx_transcription.api.openapi           # rewrite docs/openapi.json
    uv run python -m mx_transcription.api.openapi --check   # exit 1 if the file drifted

The committed file is what independent clients (mx-knowledge, the future
mx-transcription-mcp) build against. `tests/test_openapi.py` fails when it no longer
matches `app.openapi()`. Adapted from mx-tts-engine `api/openapi.py` (9374bcb).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from mx_transcription.api.app import create_app
from mx_transcription.config import Settings

DEFAULT_OUTPUT = Path("docs/openapi.json")


def build_openapi() -> dict[str, Any]:
    """The live schema. Building the app needs a key, never a database or Temporal."""
    return create_app(Settings(api_key="openapi-export")).openapi()


def render_openapi() -> str:
    return json.dumps(build_openapi(), indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export docs/openapi.json")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--check", action="store_true", help="fail if the file differs")
    args = parser.parse_args(argv)
    rendered = render_openapi()
    current = args.output.read_text(encoding="utf-8") if args.output.is_file() else None
    if args.check:
        if current != rendered:
            print(
                f"{args.output} is out of date; run: uv run python -m mx_transcription.api.openapi"
            )
            return 1
        print(f"{args.output} is up to date")
        return 0
    if current != rendered:
        args.output.write_text(rendered, encoding="utf-8")
        print(f"wrote {args.output}")
    else:
        print(f"{args.output} already up to date")
    return 0


if __name__ == "__main__":
    sys.exit(main())
