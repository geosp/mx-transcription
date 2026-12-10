"""Storage keys, safe file writes and the filesystem artifact store.

`test_sanitize_filename`, `test_checksum` and `test_source_keys` adapt MxWhisper's
`tests/test_media_sourcing_services.py` tests of the same names (00d5f45), which
checked `sanitize_filename`, `calculate_checksum` and `generate_file_path`.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from mx_transcription.storage.files import (
    BoundedFileWriter,
    UnsafePathError,
    UploadRejectedError,
    UploadTooLargeError,
    safe_resolve_under,
    sha256_file,
)
from mx_transcription.storage.filesystem import FilesystemArtifactStore
from mx_transcription.storage.keys import (
    artifact_key,
    check_key,
    engine_result_key,
    normalized_audio_key,
    sanitize_filename,
    source_key,
)

JOB = "0123456789abcdef0123456789abcdef"


@pytest.mark.parametrize(
    ("original", "expected"),
    [
        # MxWhisper's cases
        ("test file.mp3", "test_file.mp3"),
        ("test@#$%file.mp3", "test_file.mp3"),
        ("a" * 300 + ".mp3", "a" * 120 + ".mp3"),
        ("___test___.mp3", "test.mp3"),
        # Traversal and odd names
        ("../../etc/passwd.mp3", "passwd.mp3"),
        ("C:\\Users\\me\\talk.WAV", "talk.wav"),
        ("..mp3", "mp3"),
        ("...", "source"),
        ("ñandú canción.ogg", "and_canci_n.ogg"),
        ("noext", "noext"),
    ],
)
def test_sanitize_filename(original: str, expected: str) -> None:
    assert sanitize_filename(original) == expected


def test_checksum(tmp_path: Path) -> None:
    path = tmp_path / "f.bin"
    data = b"x" * (3 * 1024 * 1024 + 7)
    path.write_bytes(data)
    assert sha256_file(path) == hashlib.sha256(data).hexdigest()


def test_source_keys() -> None:
    assert source_key(JOB, "My Talk.mp3") == f"jobs/{JOB}/source/My_Talk.mp3"
    assert normalized_audio_key(JOB) == f"jobs/{JOB}/work/audio.flac"
    assert engine_result_key(JOB) == f"jobs/{JOB}/work/engine-result.json"
    assert artifact_key(JOB, "srt") == f"jobs/{JOB}/artifacts/transcript.srt"
    with pytest.raises(UnsafePathError):
        source_key("../x", "a.mp3")


@pytest.mark.parametrize("key", ["", "/abs", "a//b", "a/../b", "a/./b", "jobs/.hidden", "a/b/"])
def test_bad_keys_are_refused(key: str) -> None:
    with pytest.raises(UnsafePathError):
        check_key(key)


def test_safe_resolve_refuses_escapes(tmp_path: Path) -> None:
    (tmp_path / "root").mkdir()
    (tmp_path / "root" / "link").symlink_to(tmp_path)
    with pytest.raises(UnsafePathError):
        safe_resolve_under(tmp_path / "root", "../x")
    with pytest.raises(UnsafePathError):
        safe_resolve_under(tmp_path / "root", "link/x")


def test_bounded_writer_hashes_limits_and_checks_header(tmp_path: Path) -> None:
    def header(head: bytes) -> None:
        if not head.startswith(b"OK"):
            raise UploadRejectedError("bad header")

    with BoundedFileWriter(tmp_path, max_bytes=10, validate_header=header, header_size=2) as w:
        w.write(b"OK")
        w.write(b"1234")
        dest = w.commit(tmp_path / "out" / "f.bin")
    assert dest.read_bytes() == b"OK1234"
    assert w.sha256 == hashlib.sha256(b"OK1234").hexdigest()

    with pytest.raises(UploadTooLargeError), BoundedFileWriter(tmp_path, max_bytes=3) as w2:
        w2.write(b"1234")
    with (
        pytest.raises(UploadRejectedError),
        BoundedFileWriter(tmp_path, max_bytes=10, validate_header=header, header_size=2) as w3,
    ):
        w3.write(b"NO")
    with pytest.raises(UploadRejectedError), BoundedFileWriter(tmp_path, max_bytes=10) as w4:
        w4.finish()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["out"]


async def test_filesystem_store_round_trip(tmp_path: Path) -> None:
    store = FilesystemArtifactStore(tmp_path / "storage")
    store.prepare()
    obj = await store.put_bytes(artifact_key(JOB, "txt"), b"hola\n")
    assert (obj.size, obj.sha256) == (5, hashlib.sha256(b"hola\n").hexdigest())
    assert await store.read_bytes(obj.key) == b"hola\n"
    assert await store.size(obj.key) == 5
    assert await store.size(artifact_key(JOB, "srt")) is None
    assert b"".join([c async for c in store.iter_bytes(obj.key, chunk_size=2)]) == b"hola\n"
    async with store.local_path(obj.key) as path:
        assert path.read_bytes() == b"hola\n"
    assert store.local_file(obj.key) is not None

    src = store.staging_dir / "upload.part"
    src.write_bytes(b"audio")
    moved = await store.put_file(source_key(JOB, "a.wav"), src)
    assert not src.exists() and moved.size == 5

    assert await store.delete_prefix(f"jobs/{JOB}/") == 2
    assert await store.size(obj.key) is None
    with pytest.raises(UnsafePathError):
        await store.read_bytes("../../etc/passwd")
    await store.check_writable()
