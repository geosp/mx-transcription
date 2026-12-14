"""The artifact storage boundary.

Business logic stores and reads objects by key (see `storage/keys.py`) through this
protocol and never builds filesystem paths. The filesystem store is the baseline; an
S3-compatible store (SeaweedFS is the preferred self-hosted option) can implement the
same protocol without changing callers. Two methods exist because media tools and HTTP
range responses need real files:

- `local_path(key)` yields a readable local file for FFmpeg or an HTTP upload: the
  object itself on the filesystem store, a temporary download on a remote store.
- `local_file(key)` returns the object's own path when the store is local, else `None`,
  so the API can serve range requests without copying.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class StoredObject:
    key: str
    size: int
    sha256: str


class ArtifactStore(Protocol):
    @property
    def staging_dir(self) -> Path:
        """A local directory for files being received before `put_file` stores them."""
        ...

    async def put_file(self, key: str, src: Path, *, sha256: str | None = None) -> StoredObject:
        """Store `src` under `key`, consuming it (it is moved or deleted)."""
        ...

    async def put_bytes(self, key: str, data: bytes) -> StoredObject: ...

    async def size(self, key: str) -> int | None:
        """The object's size in bytes, or `None` when it does not exist."""
        ...

    async def read_bytes(self, key: str) -> bytes: ...

    def iter_bytes(self, key: str, *, chunk_size: int = 1024 * 1024) -> AsyncIterator[bytes]: ...

    def local_path(self, key: str) -> AbstractAsyncContextManager[Path]: ...

    def local_file(self, key: str) -> Path | None: ...

    def source_attempt_objects(self, job_id: str | None = None) -> dict[str, list[str]]: ...

    async def delete_prefix(self, prefix: str) -> int:
        """Delete every object at or below the path component `prefix`; return how many."""
        ...

    async def check_writable(self) -> None:
        """Raise when the store cannot accept writes (readiness checks)."""
        ...
