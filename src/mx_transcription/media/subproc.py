"""Run FFmpeg and FFprobe safely from async code.

- Arguments are a list passed to `exec`, never a shell string, so file names cannot
  inject commands.
- The child leads its own process group (`start_new_session=True`). On timeout or
  cancellation the whole group gets `SIGKILL`, so helpers it spawned die with it.
- Output is captured with a cap, so a chatty tool cannot exhaust memory.

Adapted from mx-tts-engine `src/mx_tts_engine/workers/subproc.py` (9374bcb), which does
the same from threads; here it is `asyncio`, because every activity is async and
Temporal delivers cancellation as `asyncio.CancelledError`.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
from collections.abc import Sequence
from dataclasses import dataclass

MAX_CAPTURE_BYTES = 4 * 1024 * 1024


class SubprocessTimeoutError(RuntimeError):
    """The subprocess ran past its timeout and was killed."""


@dataclass(frozen=True)
class CompletedCommand:
    args: list[str]
    returncode: int
    stdout: bytes
    stderr: bytes

    def stderr_text(self, limit: int = 2000) -> str:
        return self.stderr.decode("utf-8", "replace").strip()[-limit:]


def _kill_group(proc: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)


async def _read_capped(stream: asyncio.StreamReader | None) -> bytes:
    if stream is None:
        return b""
    data = bytearray()
    while chunk := await stream.read(65536):
        if len(data) < MAX_CAPTURE_BYTES:
            data += chunk[: MAX_CAPTURE_BYTES - len(data)]
    return bytes(data)


async def run_command(cmd: Sequence[str], *, timeout_sec: float) -> CompletedCommand:
    """Run `cmd` to completion; the caller checks `returncode`.

    Raises `SubprocessTimeoutError` after `timeout_sec`, and re-raises
    `asyncio.CancelledError`, both after killing the process group.
    """
    args = list(cmd)
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        async with asyncio.timeout(timeout_sec):
            stdout, stderr = await asyncio.gather(
                _read_capped(proc.stdout), _read_capped(proc.stderr)
            )
            returncode = await proc.wait()
    except TimeoutError:
        _kill_group(proc)
        await proc.wait()
        raise SubprocessTimeoutError(
            f"{args[0]} exceeded {timeout_sec:.0f}s and was killed"
        ) from None
    except BaseException:
        _kill_group(proc)
        with contextlib.suppress(Exception):
            await asyncio.shield(proc.wait())
        raise
    return CompletedCommand(args, returncode, stdout, stderr)
