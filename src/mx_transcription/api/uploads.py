"""Streaming, size-bounded `multipart/form-data` uploads.

FastAPI's `UploadFile` spools the whole body to a temp file before the handler runs and
has no size limit (MxWhisper went further and read uploads into memory). Here the body
is parsed as it arrives and the file part streams into a `BoundedFileWriter` in the
store's staging directory, which stops at the byte limit (413), checks the leading bytes
as soon as they arrive (422) and hashes the content on the way.

Form fields must come before the file part. When the file part starts, `before_file`
runs with the fields received so far, so a request that names an unknown engine or an
unsupported language is refused before the media is uploaded.

Adapted from mx-tts-engine `api/uploads.py` (9374bcb).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import Request
from python_multipart.exceptions import FormParserError
from python_multipart.multipart import MultipartParser, parse_options_header

from mx_transcription.api.errors import ApiError, ErrorCode
from mx_transcription.media.sniff import HEADER_SIZE, check_filename, validate_media_header
from mx_transcription.storage.files import (
    BoundedFileWriter,
    UploadRejectedError,
    UploadTooLargeError,
)

MULTIPART_OVERHEAD_BYTES = 64 * 1024
MAX_TEXT_FIELD_BYTES = 4096
MAX_TEXT_FIELDS = 16

BeforeFile = Callable[[dict[str, str]], Awaitable[None]]


class _FieldOrderError(UploadRejectedError):
    pass


@dataclass
class ReceivedUpload:
    """A fully received upload in a staging temp file. The caller owns `path`."""

    path: Path
    filename: str
    content_type: str | None
    size: int
    sha256: str
    fields: dict[str, str] = field(default_factory=dict)


class _State:
    def __init__(self, staging_dir: Path, file_field: str, max_bytes: int) -> None:
        self.staging_dir = staging_dir
        self.file_field = file_field
        self.max_bytes = max_bytes
        self.writer: BoundedFileWriter | None = None
        self.filename = ""
        self.content_type: str | None = None
        self.fields: dict[str, str] = {}
        self.text_parts = 0
        self.file_started = False
        self.file_done = False
        self.ended = False
        self._header_field = b""
        self._header_value = b""
        self._headers: dict[bytes, bytes] = {}
        self._part_name = ""
        self._part_is_file = False
        self._buffer = b""

    def on_part_begin(self) -> None:
        self._headers, self._part_name, self._part_is_file, self._buffer = {}, "", False, b""

    def on_header_field(self, data: bytes, start: int, end: int) -> None:
        self._header_field += data[start:end]

    def on_header_value(self, data: bytes, start: int, end: int) -> None:
        self._header_value += data[start:end]

    def on_header_end(self) -> None:
        self._headers[self._header_field.lower()] = self._header_value
        self._header_field, self._header_value = b"", b""

    def on_headers_finished(self) -> None:
        _, params = parse_options_header(self._headers.get(b"content-disposition"))
        self._part_name = params.get(b"name", b"").decode("utf-8", "replace")
        if self.file_done:
            raise _FieldOrderError("send form fields before the file part")
        if b"filename" not in params:
            return
        if self._part_name != self.file_field or self.writer is not None:
            raise UploadRejectedError(f"unexpected file field {self._part_name!r}")
        self.filename = params[b"filename"].decode("utf-8", "replace")
        check_filename(self.filename)
        part_type = self._headers.get(b"content-type")
        self.content_type = part_type.decode("latin-1")[:255] if part_type else None
        self._part_is_file = True
        self.file_started = True
        self.writer = BoundedFileWriter(
            self.staging_dir,
            max_bytes=self.max_bytes,
            validate_header=validate_media_header,
            header_size=HEADER_SIZE,
        )

    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        if self._part_is_file:
            assert self.writer is not None
            self.writer.write(data[start:end])
            return
        self._buffer += data[start:end]
        if len(self._buffer) > MAX_TEXT_FIELD_BYTES:
            raise UploadRejectedError(f"form field {self._part_name!r} is too long")

    def on_part_end(self) -> None:
        if self._part_is_file:
            self.file_done = True
            return
        self.text_parts += 1
        if self.text_parts > MAX_TEXT_FIELDS:
            raise UploadRejectedError(f"more than {MAX_TEXT_FIELDS} form fields")
        if self._part_name:
            self.fields[self._part_name] = self._buffer.decode("utf-8", "replace")

    def on_end(self) -> None:
        self.ended = True


@contextmanager
def _upload_errors() -> Iterator[None]:
    try:
        yield
    except UploadTooLargeError as exc:
        raise ApiError(ErrorCode.PAYLOAD_TOO_LARGE, str(exc)) from exc
    except _FieldOrderError as exc:
        raise ApiError(ErrorCode.VALIDATION_ERROR, str(exc)) from exc
    except UploadRejectedError as exc:
        raise ApiError(ErrorCode.UNSUPPORTED_MEDIA, str(exc)) from exc
    except FormParserError as exc:
        raise ApiError(ErrorCode.VALIDATION_ERROR, f"malformed multipart body: {exc}") from exc


async def receive_upload(
    request: Request,
    *,
    staging_dir: Path,
    max_bytes: int,
    before_file: BeforeFile | None = None,
    file_field: str = "file",
) -> ReceivedUpload:
    content_type, params = parse_options_header(request.headers.get("content-type"))
    boundary = params.get(b"boundary")
    if content_type != b"multipart/form-data" or not boundary:
        raise ApiError(ErrorCode.VALIDATION_ERROR, "expected a multipart/form-data body")
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > max_bytes + MULTIPART_OVERHEAD_BYTES:
        raise ApiError(ErrorCode.PAYLOAD_TOO_LARGE, f"upload exceeds the {max_bytes}-byte limit")

    state = _State(staging_dir, file_field, max_bytes)
    callbacks: Any = {
        "on_part_begin": state.on_part_begin,
        "on_part_data": state.on_part_data,
        "on_part_end": state.on_part_end,
        "on_header_field": state.on_header_field,
        "on_header_value": state.on_header_value,
        "on_header_end": state.on_header_end,
        "on_headers_finished": state.on_headers_finished,
        "on_end": state.on_end,
    }
    parser = MultipartParser(boundary, callbacks)
    max_body = max_bytes + MULTIPART_OVERHEAD_BYTES
    received = 0
    checked = before_file is None
    try:
        with _upload_errors():
            async for chunk in request.stream():
                received += len(chunk)
                if received > max_body:
                    raise UploadTooLargeError(f"upload exceeds the {max_bytes}-byte limit")
                parser.write(chunk)
                if state.file_started and not checked:
                    assert before_file is not None
                    checked = True
                    await before_file(dict(state.fields))
            parser.finalize()
            if state.writer is None or not state.file_done or not state.ended:
                raise UploadRejectedError(f"missing file field {file_field!r}")
            path = state.writer.detach()
    except BaseException:
        if state.writer is not None:
            state.writer.discard()
        raise
    return ReceivedUpload(
        path=path,
        filename=state.filename,
        content_type=state.content_type,
        size=state.writer.size,
        sha256=state.writer.sha256,
        fields=state.fields,
    )


def multipart_openapi(
    fields: dict[str, dict[str, Any]], *, file_field: str = "file"
) -> dict[str, Any]:
    """`openapi_extra` describing a multipart body for a route that reads the raw request."""
    properties: dict[str, Any] = {
        **fields,
        file_field: {
            "type": "string",
            "format": "binary",
            "description": "The audio or video file. Send it after the other fields.",
        },
    }
    return {
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": [file_field],
                        "properties": properties,
                    },
                    "encoding": {file_field: {"contentType": "audio/*, video/*"}},
                }
            },
        }
    }
