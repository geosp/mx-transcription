"""Filesystem implementation of `ArtifactStore`, rooted at `STORAGE_ROOT`.

Keys map to paths under the root after `check_key()` and `safe_resolve_under()`, so no
key can name a file outside it. Writes are atomic (temp file plus `os.replace`) and use
`.staging/` under the same root, so the final move never crosses filesystems. Every
service that touches storage (API, CPU worker, transcription worker) mounts the same
root.
"""

from __future__ import annotations

import asyncio
import os
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from mx_transcription.storage.base import StoredObject
from mx_transcription.storage.files import (
    atomic_write_bytes,
    reserve_temp_path,
    safe_resolve_under,
    sha256_file,
)
from mx_transcription.storage.keys import check_key

STAGING_DIRNAME = ".staging"


class FilesystemArtifactStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._staging = root / STAGING_DIRNAME

    def prepare(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self._staging.mkdir(parents=True, exist_ok=True)

    @property
    def staging_dir(self) -> Path:
        self._staging.mkdir(parents=True, exist_ok=True)
        return self._staging

    def _path(self, key: str) -> Path:
        return safe_resolve_under(self.root, check_key(key))

    async def put_file(self, key: str, src: Path, *, sha256: str | None = None) -> StoredObject:
        dest = self._path(key)

        def move() -> StoredObject:
            digest = sha256 or sha256_file(src)
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.replace(src, dest)
            return StoredObject(key=key, size=dest.stat().st_size, sha256=digest)

        return await asyncio.to_thread(move)

    async def put_bytes(self, key: str, data: bytes) -> StoredObject:
        import hashlib

        dest = self._path(key)
        await asyncio.to_thread(atomic_write_bytes, dest, data, staging=self.staging_dir)
        return StoredObject(key=key, size=len(data), sha256=hashlib.sha256(data).hexdigest())

    async def size(self, key: str) -> int | None:
        path = self._path(key)
        try:
            return path.stat().st_size if path.is_file() else None
        except FileNotFoundError:
            return None

    async def read_bytes(self, key: str) -> bytes:
        return await asyncio.to_thread(self._path(key).read_bytes)

    async def iter_bytes(self, key: str, *, chunk_size: int = 1024 * 1024) -> AsyncIterator[bytes]:
        path = self._path(key)
        with path.open("rb") as fh:
            while chunk := await asyncio.to_thread(fh.read, chunk_size):
                yield chunk

    @asynccontextmanager
    async def local_path(self, key: str) -> AsyncIterator[Path]:
        path = self._path(key)
        if not path.is_file():
            raise FileNotFoundError(key)
        yield path

    def local_file(self, key: str) -> Path | None:
        path = self._path(key)
        return path if path.is_file() else None

    async def delete_prefix(self, prefix: str) -> int:
        check_key(prefix.rstrip("/"))
        target = safe_resolve_under(self.root, prefix.rstrip("/"))
        if target == self.root.resolve():
            raise ValueError("refusing to delete the storage root")

        def remove() -> int:
            if target.is_file():
                target.unlink()
                return 1
            if not target.is_dir():
                return 0
            count = sum(1 for p in target.rglob("*") if p.is_file())
            shutil.rmtree(target)
            return count

        return await asyncio.to_thread(remove)

    async def check_writable(self) -> None:
        def probe() -> None:
            path = reserve_temp_path(self.staging_dir, prefix=".ready-", suffix=".probe")
            path.unlink()

        await asyncio.to_thread(probe)
