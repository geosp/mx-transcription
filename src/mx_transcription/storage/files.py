"""Safe local file handling: path confinement, bounded hashed writes, atomic commits.

Every write lands in a uniquely named temp file and is moved into place with
`os.replace()`, so readers never see a half-written file. `BoundedFileWriter` enforces
a byte limit and computes the SHA-256 while the bytes stream in, so an upload is hashed
without being read twice or held in memory.

Adapted from mx-tts-engine `src/mx_tts_engine/storage/media.py` (9374bcb): adds the
running SHA-256 and drops the owner-directory checks that mx-tts-engine's deletable
presentations needed. `sha256_file` follows MxWhisper's
`AudioFileService.calculate_checksum` (00d5f45).
"""

from __future__ import annotations

import hashlib
import os
import secrets
from collections.abc import Callable
from pathlib import Path
from types import TracebackType

HeaderValidator = Callable[[bytes], None]


class UnsafePathError(ValueError):
    """A path or key would escape its root, or is not a plain component."""


class UploadTooLargeError(ValueError):
    """An upload exceeded its byte limit."""


class UploadRejectedError(ValueError):
    """An upload has the wrong name, extension or leading bytes."""


def sha256_file(path: Path, *, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def safe_resolve_under(root: Path, *parts: str | Path) -> Path:
    """Join `parts` onto `root` and refuse a result outside it (`..`, absolute, symlinks)."""
    base = root.resolve()
    candidate = base.joinpath(*parts).resolve()
    if candidate != base and not candidate.is_relative_to(base):
        raise UnsafePathError(f"path escapes storage root: {Path(*parts)!s}")
    return candidate


def reserve_temp_path(directory: Path, *, prefix: str, suffix: str) -> Path:
    """Create an empty, uniquely named file (0666 & ~umask, unlike `mkstemp`'s 0600)."""
    directory.mkdir(parents=True, exist_ok=True)
    for _ in range(100):
        path = directory / f"{prefix}{secrets.token_hex(8)}{suffix}"
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
        except FileExistsError:
            continue
        os.close(fd)
        return path
    raise FileExistsError(f"could not reserve a temporary file name in {directory}")


class BoundedFileWriter:
    """Stream chunks into a temp file, enforcing a size limit and a header check.

    Use as a context manager: the temp file is deleted on exit unless it was moved away
    with `commit()` or handed over through `detach()`.
    """

    def __init__(
        self,
        directory: Path,
        *,
        max_bytes: int,
        validate_header: HeaderValidator | None = None,
        header_size: int = 16,
    ) -> None:
        self.max_bytes = max_bytes
        self.size = 0
        self._digest = hashlib.sha256()
        self._validate_header = validate_header
        self._header_size = header_size
        self._head = b""
        self._header_checked = validate_header is None
        self.tmp_path = reserve_temp_path(directory, prefix=".upload-", suffix=".part")
        self._file = self.tmp_path.open("wb")
        self._owned = True

    @property
    def sha256(self) -> str:
        return self._digest.hexdigest()

    @property
    def head(self) -> bytes:
        return self._head

    def write(self, chunk: bytes) -> None:
        if not chunk:
            return
        self.size += len(chunk)
        if self.size > self.max_bytes:
            raise UploadTooLargeError(f"upload exceeds the {self.max_bytes}-byte limit")
        if len(self._head) < self._header_size:
            self._head += chunk[: self._header_size - len(self._head)]
            if not self._header_checked and len(self._head) >= self._header_size:
                self._check_header()
        self._digest.update(chunk)
        self._file.write(chunk)

    def _check_header(self) -> None:
        assert self._validate_header is not None
        self._header_checked = True
        self._validate_header(self._head)

    def finish(self) -> None:
        """Flush to disk; run the header check if the file was shorter than the header."""
        if self._file.closed:
            return
        if self.size == 0:
            raise UploadRejectedError("upload is empty")
        if not self._header_checked:
            self._check_header()
        self._file.flush()
        os.fsync(self._file.fileno())
        self._file.close()

    def commit(self, dest: Path) -> Path:
        self.finish()
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.replace(self.tmp_path, dest)
        self._owned = False
        return dest

    def detach(self) -> Path:
        """Finish and hand the temp file to the caller, who must remove or move it."""
        self.finish()
        self._owned = False
        return self.tmp_path

    def discard(self) -> None:
        if not self._file.closed:
            self._file.close()
        if self._owned:
            self.tmp_path.unlink(missing_ok=True)

    def __enter__(self) -> BoundedFileWriter:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.discard()


def atomic_write_bytes(dest: Path, data: bytes, *, staging: Path) -> Path:
    """Write `data` to a temp file in `staging`, then move it onto `dest`."""
    tmp = reserve_temp_path(staging, prefix=".write-", suffix=".part")
    try:
        with tmp.open("wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest
