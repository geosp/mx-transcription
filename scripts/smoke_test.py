#!/usr/bin/env python3
"""Independent HTTP smoke test for a running mx-transcription stack.

Standard library only and no project imports, so it exercises the published API the way
an outside client (mx-knowledge, a future MCP server) would:

    MXT_URL=http://127.0.0.1:8020 MXT_API_KEY=... python3 scripts/smoke_test.py FILE [FILE...]

For each file it submits a job (with an Idempotency-Key, then replays it), follows the SSE
stream to a terminal status, fetches the transcript, a time range of segments and every
artifact, and checks each artifact's size and SHA-256 against the listing. Then it checks
representative failures: a bad key, an unsupported language, a non-media upload, media
that fails probing, and cancellation. Exits non-zero on the first failed check.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

BASE = os.environ.get("MXT_URL", "http://127.0.0.1:8020").rstrip("/")
KEY = os.environ.get("MXT_API_KEY", "")


class Failure(Exception):
    pass


def check(condition: bool, message: str) -> None:
    if not condition:
        raise Failure(message)
    print(f"  ok  {message}")


def request(
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    auth: bool = True,
) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(BASE + path, data=body, method=method)
    if auth:
        req.add_header("Authorization", f"Bearer {KEY}")
    for name, value in (headers or {}).items():
        req.add_header(name, value)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, {k.lower(): v for k, v in err.headers.items()}, err.read()


def get_json(path: str) -> Any:
    status, _, body = request("GET", path)
    if status != 200:
        raise Failure(f"GET {path} -> {status}: {body[:200]!r}")
    return json.loads(body)


def multipart(fields: dict[str, str], filename: str, content: bytes) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        for name, value in fields.items()
    ]
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: application/octet-stream\r\n\r\n".encode()
        + content
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def submit(
    filename: str, content: bytes, fields: dict[str, str], key: str | None = None
) -> tuple[int, dict[str, str], Any]:
    body, content_type = multipart(fields, filename, content)
    headers = {"Content-Type": content_type}
    if key:
        headers["Idempotency-Key"] = key
    status, resp_headers, raw = request(
        "POST", "/api/v1/transcriptions", body=body, headers=headers
    )
    return status, resp_headers, json.loads(raw) if raw else None


def follow_events(job_id: str, timeout: float = 1800) -> tuple[dict[str, Any], list[str]]:
    """Read the SSE stream until it closes; return the last state and the event names."""
    req = urllib.request.Request(f"{BASE}/api/v1/transcriptions/{job_id}/events")
    req.add_header("Authorization", f"Bearer {KEY}")
    names: list[str] = []
    last: dict[str, Any] = {}
    deadline = time.monotonic() + timeout
    event, data = "", []
    with urllib.request.urlopen(req, timeout=60) as stream:
        for raw_line in stream:
            line = raw_line.decode().rstrip("\n")
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                data.append(line[6:])
            elif line == "" and event:
                last = json.loads("\n".join(data))
                names.append(event)
                stage = f"{last.get('status')}/{last.get('stage')} {last.get('progress', 0):.2f}"
                print(f"      event {event}: {stage}")
                event, data = "", []
            if time.monotonic() > deadline:
                raise Failure("timed out following events")
    return last, names


def transcribe(path: Path, fields: dict[str, str]) -> None:
    print(f"\n== {path.name} {fields}")
    content = path.read_bytes()
    key = f"smoke-{uuid.uuid4().hex}"
    status, headers, job = submit(path.name, content, fields, key)
    check(status == 202, f"submitted -> 202 (job {job and job.get('id')})")
    replay_status, replay_headers, replay = submit(path.name, content, fields, key)
    check(
        replay_status == 200 and replay["id"] == job["id"]
        and replay_headers.get("idempotent-replayed") == "true",
        "same Idempotency-Key replays the same job",
    )  # fmt: skip
    started = time.monotonic()
    final, names = follow_events(job["id"])
    elapsed = time.monotonic() - started
    check(
        names[0] == "snapshot" and final["status"] == "complete",
        f"SSE ended complete after {elapsed:.1f}s ({len(names)} events)",
    )
    result = final["result"]
    print(
        f"      language={result['language']} ({result['language_source']}, "
        f"p={result['language_probability']}) segments={result['segment_count']} "
        f"words={result['word_count']} model={result['model']}@{result['model_version']}"
    )

    polled = get_json(f"/api/v1/transcriptions/{job['id']}")
    check(polled["status"] == "complete" and polled["progress"] == 1.0, "polling agrees")

    transcript = get_json(f"/api/v1/transcriptions/{job['id']}/transcript")
    check(transcript["schema_version"] == "1.0", "canonical transcript schema 1.0")
    check(transcript["source"]["sha256"] == hashlib.sha256(content).hexdigest(),
          "source SHA-256 recorded")  # fmt: skip
    segments = transcript["segments"]
    check(bool(segments) and all(
        transcript["text"][s["char_start"]:s["char_end"]] == s["text"] for s in segments
    ), "segment char offsets locate their text")  # fmt: skip
    check(all(s["start_seconds"] <= s["end_seconds"] for s in segments), "timestamps ordered")
    print(f"      text: {transcript['text'][:160]!r}")

    middle = segments[len(segments) // 2]["start_seconds"]
    page = get_json(f"/api/v1/transcriptions/{job['id']}/segments?start_seconds={middle}&limit=2")
    check(page["items"] and page["items"][0]["end_seconds"] > middle, "time-range segment query")

    artifacts = get_json(f"/api/v1/transcriptions/{job['id']}/artifacts")
    for art in artifacts:
        status, art_headers, data = request("GET", art["url"])
        check(
            status == 200 and len(data) == art["size_bytes"]
            and hashlib.sha256(data).hexdigest() == art["sha256"],
            f"artifact {art['format']}: {art['size_bytes']} bytes, SHA-256 matches",
        )  # fmt: skip
        if art["format"] == "srt":
            print("      " + data.decode()[:120].replace("\n", "\n      "))


def failures(sample: Path) -> None:
    print("\n== failure handling")
    status, _, _ = request("GET", "/api/v1/transcriptions", auth=False)
    check(status == 401, "missing key -> 401")
    status, _, job = submit(sample.name, sample.read_bytes(), {"language": "xx"})
    check(status == 422 and job["code"] == "unsupported_capability", "unknown language -> 422")
    status, _, job = submit("notes.mp3", b"<html>not audio</html>", {})
    check(status == 422 and job["code"] == "unsupported_media", "non-media upload -> 422")
    status, _, job = submit("broken.mp3", b"ID3\x04" + b"\x00" * 4096, {})
    check(status == 202, "media that only looks valid is accepted for probing")
    final, _ = follow_events(job["id"], timeout=120)
    check(final["status"] == "failed" and final["error"]["code"] == "media_invalid",
          f"probing fails it: {final['error']}")  # fmt: skip
    status, _, job = submit(sample.name, sample.read_bytes(), {"word_timestamps": "true"})
    check(status == 202, "submitted a job to cancel")
    time.sleep(1.0)
    status, _, cancelled = request("POST", f"/api/v1/transcriptions/{job['id']}/cancel")
    check(status in (202, 409), f"cancel -> {status}")
    final, _ = follow_events(job["id"], timeout=120)
    check(final["status"] in ("cancelled", "complete"), f"job ends {final['status']}")
    status, _, _ = request("DELETE", f"/api/v1/transcriptions/{job['id']}")
    check(status == 204, "terminal job deleted -> 204")


def main() -> int:
    if not KEY or len(sys.argv) < 2:
        print(__doc__)
        return 2
    try:
        check(get_json("/healthz")["status"] == "ok", "liveness")
        status, _, body = request("GET", "/readyz", auth=False)
        check(status == 200, f"readiness {json.loads(body)['checks']}")
        engines = get_json("/api/v1/engines")
        engine = engines["engines"][0]
        check(engine["state"] == "running", f"engine {engine['name']} running {engine['model']}")
        for arg in sys.argv[1:]:
            path, _, extra = arg.partition("::")
            fields = dict(item.split("=", 1) for item in extra.split(",") if item)
            transcribe(Path(path), {"word_timestamps": "true", **fields})
        failures(Path(sys.argv[1].partition("::")[0]))
    except Failure as exc:
        print(f"  FAIL {exc}")
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
