"""`/api/v1/transcriptions`: submit media and follow a transcription job to its artifacts.

Lifecycle of `POST`:

1. Form fields (before the file) are parsed. A keyed request whose key already has a job
   skips engine resolution and gating; otherwise the selected engine's live capabilities
   are checked: unknown engine or bad field 422, unsupported language/option 422
   (`unsupported_capability`), disabled engine 409, unreachable engine 503. An omitted
   engine resolves to the current default and is stored on the job.
2. The file streams to staging (size limit 413, leading-byte check 422) and is hashed.
3. With an `Idempotency-Key`, an existing job for the same key and request is returned
   (200, `Idempotent-Replayed: true`); a different request is 409. A replay's
   fingerprint uses the stored job's engine when the request omits one, and a
   still-`queued` replay confirms the workflow, starting it when missing.
4. The source is stored, the job row inserted (`queued`) and `TranscriptionWorkflow`
   started from the stored row. A confirmed rejection (definitive rejection plus a probe
   confirming no workflow) or an unresolved start keeps the row and files and answers 503
   with `Location`, retryable with the same key; a rejection whose probe finds the workflow
   returns 202; replays never delete.

`POST /from-url` is the same contract with a JSON body carrying a media link instead
of a file: the URL is validated here (scheme, length, credentials, literal private IP),
the fingerprint covers the normalized URL, and the source fields stay null until the
`fetch_media` workflow step downloads the media. URL ingestion is served only when a
fetcher is configured; otherwise the endpoint answers 409 `ingestion_disabled`.

The job then reports `stage`/`progress` (polling `GET` or SSE `/events`). Once complete,
the canonical transcript, paged segments and every artifact format are available until
the job is deleted.

Route handlers only translate HTTP; storage, persistence and orchestration live in the
repositories, the store and the workflow gateway.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit, urlunsplit

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from mx_transcription.api.auth import (
    SettingsDep,
    key_fingerprint,
    presented_key,
    require_api_key,
    require_stream_auth,
)
from mx_transcription.api.engines import gate_submission, resolve_engine
from mx_transcription.api.errors import ApiError, ErrorCode, error_responses, not_found
from mx_transcription.api.events import job_event_stream
from mx_transcription.api.services import Services, ServicesDep, WorkflowStartRejected
from mx_transcription.api.uploads import multipart_openapi, receive_upload
from mx_transcription.config import Settings
from mx_transcription.domain.jobs import JobStatus
from mx_transcription.formats import ARTIFACT_FORMATS, FORMATS, ArtifactFormat
from mx_transcription.persistence.repositories import (
    ArtifactRecord,
    DuplicateIdempotencyKey,
    JobRecord,
    SegmentRecord,
    reconcile_job,
)
from mx_transcription.storage.keys import check_job_id, job_prefix, sanitize_filename, source_key
from mx_transcription.workers.types import TranscriptionInput, transcription_workflow_id

logger = logging.getLogger(__name__)

PREFIX = "/api/v1/transcriptions"
FORM_FIELDS = ("engine", "language", "word_timestamps", "formats", "options")
IDEMPOTENCY_KEY_MAX = 128

router = APIRouter(
    prefix=PREFIX, tags=["transcriptions"], responses=error_responses(ErrorCode.UNAUTHORIZED)
)
protected = [Depends(require_api_key)]


# -- Models -----------------------------------------------------------------------------


class SourceOut(BaseModel):
    # For URL jobs these are null until the download lands; `url` is the submitted link.
    filename: str | None
    content_type: str | None
    size_bytes: int | None
    sha256: str | None
    duration_seconds: float | None = Field(description="Known once media is prepared.")
    has_video: bool | None = None
    url: str | None = None


class JobErrorOut(BaseModel):
    code: str = Field(description="Stable failure code, e.g. `media_invalid`, `engine_rejected`.")
    message: str


class JobLinks(BaseModel):
    self: str
    events: str
    transcript: str | None = None
    segments: str | None = None
    artifacts: str | None = None


class TranscriptionJobOut(BaseModel):
    id: str
    status: JobStatus
    stage: str = Field(
        description="`queued`, `downloading`, `preparing`, `transcribing`, `finalizing`, `done`."
    )
    progress: float = Field(ge=0, le=1, description="Overall progress from 0 to 1.")
    progress_detail: dict[str, Any] | None = Field(
        default=None, description="While transcribing: `processed_seconds`, `total_seconds`."
    )
    engine: str = Field(description="The engine this job runs on; never changes.")
    language: str | None = Field(description="Requested language; `null` means detect.")
    word_timestamps: bool
    options: dict[str, Any]
    formats: list[str]
    source: SourceOut
    result: dict[str, Any] | None = Field(
        default=None, description="Summary once complete: language, counts, model, warnings."
    )
    error: JobErrorOut | None = None
    cancel_requested: bool
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    links: JobLinks


class TranscriptionJobList(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[TranscriptionJobOut]


class WordOut(BaseModel):
    text: str
    start_seconds: float
    end_seconds: float
    probability: float | None = None


class SegmentOut(BaseModel):
    id: str
    index: int
    start_seconds: float
    end_seconds: float
    text: str
    char_start: int
    char_end: int
    speaker: str | None
    words: list[WordOut] | None


class SegmentPage(BaseModel):
    total: int = Field(description="Segments matching the filter.")
    offset: int
    limit: int
    next_offset: int | None
    items: list[SegmentOut]


class ArtifactOut(BaseModel):
    format: str
    content_type: str
    size_bytes: int
    sha256: str
    created_at: datetime
    url: str


class ParsedFields(BaseModel):
    engine: str | None
    language: str | None
    word_timestamps: bool
    formats: list[ArtifactFormat]
    options: dict[str, Any]


class FromUrlIn(BaseModel):
    """JSON body of `POST /from-url`; same fields as the upload form minus the file."""

    model_config = ConfigDict(extra="forbid")

    url: str
    engine: str | None = None
    language: str | None = None
    word_timestamps: bool = False
    formats: list[str] | None = None
    options: dict[str, Any] | None = None


# -- Helpers ----------------------------------------------------------------------------


def job_out(job: JobRecord) -> TranscriptionJobOut:
    base = f"{PREFIX}/{job.id}"
    complete = job.status == "complete"
    source_media = (job.media or {}).get("source") or {}
    return TranscriptionJobOut(
        id=job.id,
        status=job.status,
        stage=job.stage,
        progress=job.progress,
        progress_detail=job.progress_detail,
        engine=job.engine,
        language=job.language,
        word_timestamps=job.word_timestamps,
        options=job.options,
        formats=job.formats,
        source=SourceOut(
            filename=job.source_filename,
            content_type=job.source_content_type,
            size_bytes=job.source_size,
            sha256=job.source_sha256,
            duration_seconds=source_media.get("duration_seconds"),
            has_video=source_media.get("has_video"),
            url=job.source_url,
        ),
        result=job.result,
        error=(
            JobErrorOut(code=job.error_code or "internal_error", message=job.error_message or "")
            if job.status == "failed"
            else None
        ),
        cancel_requested=job.cancel_requested,
        created_at=job.created_at,
        updated_at=job.updated_at,
        started_at=job.started_at,
        completed_at=job.completed_at,
        links=JobLinks(
            self=base,
            events=f"{base}/events",
            transcript=f"{base}/transcript" if complete else None,
            segments=f"{base}/segments" if complete else None,
            artifacts=f"{base}/artifacts" if complete else None,
        ),
    )


def _bool(name: str, value: str) -> bool:
    lowered = value.strip().lower()
    if lowered in ("true", "1", "yes", "on"):
        return True
    if lowered in ("false", "0", "no", "off", ""):
        return False
    raise ApiError(ErrorCode.VALIDATION_ERROR, f"{name} must be true or false")


def parse_fields(fields: dict[str, str]) -> ParsedFields:
    unknown = sorted(set(fields) - set(FORM_FIELDS))
    if unknown:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            f"unknown form field(s) {unknown}; allowed: {', '.join(FORM_FIELDS)}, file",
        )
    language = (fields.get("language") or "").strip().lower() or None
    if language == "auto":
        language = None
    if language is not None and not (2 <= len(language) <= 3 and language.isalpha()):
        raise ApiError(ErrorCode.VALIDATION_ERROR, "language must be an ISO 639-1 code or 'auto'")
    formats_raw = [f.strip().lower() for f in (fields.get("formats") or "").split(",") if f.strip()]
    bad = sorted(set(formats_raw) - set(ARTIFACT_FORMATS))
    if bad:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            f"unknown format(s) {bad}; allowed: {', '.join(ARTIFACT_FORMATS)}",
        )
    wanted = set(formats_raw) or set(ARTIFACT_FORMATS)
    formats = [f for f in ARTIFACT_FORMATS if f in wanted or f == "json"]
    options: dict[str, Any] = {}
    if fields.get("options", "").strip():
        try:
            options = json.loads(fields["options"])
        except ValueError as exc:
            raise ApiError(ErrorCode.VALIDATION_ERROR, "options must be a JSON object") from exc
        if not isinstance(options, dict):
            raise ApiError(ErrorCode.VALIDATION_ERROR, "options must be a JSON object")
    engine = (fields.get("engine") or "").strip() or None
    return ParsedFields(
        engine=engine,
        language=language,
        word_timestamps=_bool("word_timestamps", fields.get("word_timestamps", "")),
        formats=formats,
        options=options,
    )


def request_fingerprint(source_sha256: str, engine: str, parsed: ParsedFields) -> str:
    canonical = json.dumps(
        {
            "engine": engine,
            "formats": parsed.formats,
            "language": parsed.language,
            "options": parsed.options,
            "source": source_sha256,
            "word_timestamps": parsed.word_timestamps,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


MAX_URL_CHARS = 2048


def _is_refused_literal_ip(host: str) -> bool:
    """Cheap submit-time refusal of literal private/refused IPs. The fetcher's
    connect-time guard is the authoritative check (it also sees what the name
    resolves to); this only answers obviously-bad URLs without creating a job."""
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False  # not a literal IP; resolution is the fetcher's problem
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or (ip.version == 4 and ip in ipaddress.ip_network("100.64.0.0/10"))
    )


def normalize_submission_url(url: str) -> str:
    """Validate and normalize a submitted URL (D3/D4): http(s) only, no credentials,
    bounded length; lowercase scheme/host, drop the fragment, keep the query."""
    raw = url.strip()
    if not raw or len(raw) > MAX_URL_CHARS:
        raise ApiError(ErrorCode.VALIDATION_ERROR, f"url must be 1-{MAX_URL_CHARS} characters")
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError as exc:
        raise ApiError(ErrorCode.VALIDATION_ERROR, "url is not parseable") from exc
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise ApiError(ErrorCode.VALIDATION_ERROR, "url scheme must be http or https")
    if parts.username is not None or parts.password is not None:
        raise ApiError(ErrorCode.VALIDATION_ERROR, "url must not carry credentials")
    host = parts.hostname or ""
    if not host:
        raise ApiError(ErrorCode.VALIDATION_ERROR, "url must have a host")
    if _is_refused_literal_ip(host):
        raise ApiError(ErrorCode.VALIDATION_ERROR, "url host is a private or reserved address")
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc = f"{netloc}:{port}"
    return urlunsplit((scheme, netloc, parts.path, parts.query, ""))


def url_fingerprint(normalized_url: str, engine: str, parsed: ParsedFields) -> str:
    """The upload fingerprint with the normalized URL in place of the file hash."""
    canonical = json.dumps(
        {
            "engine": engine,
            "formats": parsed.formats,
            "language": parsed.language,
            "options": parsed.options,
            "url": normalized_url,
            "word_timestamps": parsed.word_timestamps,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


async def _get_job(services: Services, job_id: str) -> JobRecord:
    check_job_id(job_id)
    job = await services.jobs.get(job_id)
    if job is None:
        raise not_found(f"transcription {job_id}")
    return job


async def _current_job(services: Services, job_id: str) -> JobRecord:
    """The job, with a job whose workflow died already marked failed."""
    job = await _get_job(services, job_id)
    if job.is_terminal:
        return job
    current = await reconcile_job(services.jobs, services.workflows, job_id)
    if current is None:
        raise not_found(f"transcription {job_id}")
    return current


async def _completed_job(services: Services, job_id: str) -> JobRecord:
    job = await _current_job(services, job_id)
    if job.status != "complete":
        raise ApiError(ErrorCode.NOT_COMPLETE, f"transcription {job_id} is {job.status}")
    return job


def _check_replay_fingerprint(job: JobRecord, fingerprint: str) -> None:
    if job.request_fingerprint != fingerprint:
        raise ApiError(
            ErrorCode.IDEMPOTENCY_CONFLICT,
            "this Idempotency-Key was already used for a different request",
        )


def _replay(job: JobRecord, response: Response) -> TranscriptionJobOut:
    response.status_code = status.HTTP_200_OK
    response.headers["Idempotent-Replayed"] = "true"
    response.headers["Location"] = f"{PREFIX}/{job.id}"
    return job_out(job)


def _download_name(job: JobRecord, extension: str) -> str:
    stem = sanitize_filename(job.source_filename or "media").rsplit(".", 1)[0] or "transcript"
    return f"{stem}.{extension}"


def _file_response(
    services: Services, artifact: ArtifactRecord, filename: str
) -> FileResponse | StreamingResponse:
    headers = {"ETag": f'"{artifact.sha256}"', "Cache-Control": "no-cache"}
    path = services.store.local_file(artifact.storage_key)
    if path is not None:
        return FileResponse(
            path, media_type=artifact.content_type, filename=filename, headers=headers
        )
    headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    headers["Content-Length"] = str(artifact.size_bytes)
    return StreamingResponse(
        services.store.iter_bytes(artifact.storage_key),
        media_type=artifact.content_type,
        headers=headers,
    )


# -- Routes -----------------------------------------------------------------------------

FIELD_DOCS: dict[str, dict[str, Any]] = {
    "engine": {"type": "string", "description": "Engine name; omit for the default engine."},
    "language": {
        "type": "string",
        "description": "ISO 639-1 code (e.g. `es`), or omit / `auto` to detect.",
    },
    "word_timestamps": {
        "type": "boolean",
        "default": False,
        "description": "Request word-level timestamps (422 if the engine cannot).",
    },
    "formats": {
        "type": "string",
        "description": "Comma-separated artifact formats from json, txt, srt, vtt (default "
        "all). The canonical JSON is always produced.",
    },
    "options": {
        "type": "string",
        "description": "JSON object of engine options listed in the engine's capabilities, "
        'e.g. `{"beam_size": 5, "vad_filter": true}`.',
    },
}


@router.post(
    "",
    response_model=TranscriptionJobOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=protected,
    summary="Submit audio or video for transcription",
    description=(
        "Multipart upload. Send form fields before the `file` part. Returns 202 with the new "
        "job and a `Location` header. With an `Idempotency-Key` header, repeating the same "
        "request returns the original job with 200 and `Idempotent-Replayed: true`; the replay "
        "is decided before the engine gate using the stored job's engine. If workflow startup "
        "is confirmed rejected or cannot be confirmed, the job and source are kept and the "
        "response is 503 `workflow_unavailable` with a `Location` header; retry with the same "
        "key. A definitive rejection whose probe finds the workflow returns 202."
    ),
    openapi_extra=multipart_openapi(FIELD_DOCS),
    responses={
        200: {"description": "Idempotent replay of an earlier identical request"},
        **error_responses(
            ErrorCode.VALIDATION_ERROR,
            ErrorCode.UNSUPPORTED_MEDIA,
            ErrorCode.UNSUPPORTED_CAPABILITY,
            ErrorCode.PAYLOAD_TOO_LARGE,
            ErrorCode.ENGINE_DISABLED,
            ErrorCode.IDEMPOTENCY_CONFLICT,
            ErrorCode.ENGINE_UNAVAILABLE,
            ErrorCode.WORKFLOW_UNAVAILABLE,
        ),
    },
)
async def submit_transcription(
    request: Request,
    response: Response,
    services: ServicesDep,
    settings: SettingsDep,
    idempotency_key: Annotated[
        str | None,
        Header(
            alias="Idempotency-Key",
            max_length=IDEMPOTENCY_KEY_MAX,
            description="Client-chosen key that makes retries of this request safe.",
        ),
    ] = None,
) -> TranscriptionJobOut:
    if idempotency_key is not None and not idempotency_key.strip():
        raise ApiError(ErrorCode.VALIDATION_ERROR, "Idempotency-Key must not be empty")
    accepted: dict[str, Any] = {}

    async def before_file(fields: dict[str, str]) -> None:
        parsed = parse_fields(fields)
        existing = (
            await services.jobs.get_by_idempotency_key(idempotency_key)
            if idempotency_key is not None
            else None
        )
        engine: str | None = None
        if existing is None:
            engine = await resolve_engine(services, parsed.engine)
            await gate_submission(
                services,
                engine,
                language=parsed.language,
                word_timestamps=parsed.word_timestamps,
                options=parsed.options,
            )
        accepted.update(parsed=parsed, engine=engine, existing=existing)

    upload = await receive_upload(
        request,
        staging_dir=services.store.staging_dir,
        max_bytes=settings.max_upload_bytes,
        before_file=before_file,
    )
    try:
        parsed: ParsedFields = accepted["parsed"]
        existing: JobRecord | None = accepted["existing"]
        if existing is not None:
            existing_id = existing.id
            existing = await services.jobs.get(existing_id)
            if existing is None:
                raise not_found(f"transcription {existing_id}")
            fingerprint = request_fingerprint(
                upload.sha256, parsed.engine or existing.engine, parsed
            )
            _check_replay_fingerprint(existing, fingerprint)
            existing = await _ensure_started_with_location(
                existing, services, settings, replay=True
            )
            return _replay(existing, response)
        engine: str = accepted["engine"]
        fingerprint = request_fingerprint(upload.sha256, engine, parsed)
        job_id = uuid.uuid4().hex
        key = source_key(job_id, upload.filename)
        stored = await services.store.put_file(key, upload.path, sha256=upload.sha256)
    finally:
        upload.path.unlink(missing_ok=True)

    try:
        job = await services.jobs.create(
            {
                "id": job_id,
                "workflow_id": transcription_workflow_id(job_id),
                "engine": engine,
                "language": parsed.language,
                "word_timestamps": parsed.word_timestamps,
                "options": parsed.options,
                "formats": list(parsed.formats),
                "idempotency_key": idempotency_key,
                "request_fingerprint": fingerprint,
                "submitted_by": key_fingerprint(presented_key(request)),
                "source_filename": upload.filename[:255],
                "source_content_type": upload.content_type,
                "source_size": stored.size,
                "source_sha256": stored.sha256,
                "source_key": key,
            }
        )
    except DuplicateIdempotencyKey:
        await services.store.delete_prefix(job_prefix(job_id))
        assert idempotency_key is not None
        existing = await services.jobs.get_by_idempotency_key(idempotency_key)
        if existing is None:
            raise
        race_fingerprint = request_fingerprint(
            upload.sha256, parsed.engine or existing.engine, parsed
        )
        _check_replay_fingerprint(existing, race_fingerprint)
        existing = await _ensure_started_with_location(
            existing, services, settings, replay=True
        )
        return _replay(existing, response)
    except BaseException:
        await services.store.delete_prefix(job_prefix(job_id))
        raise

    await services.artifacts.put(
        job_id,
        kind="source",
        format=upload.filename.rsplit(".", 1)[-1].lower()[:16],
        storage_key=key,
        content_type=upload.content_type or "application/octet-stream",
        size_bytes=stored.size,
        sha256=stored.sha256,
    )
    job = await _ensure_started_with_location(job, services, settings, replay=False)
    logger.info("accepted job %s on engine %s (%d bytes)", job.id, engine, stored.size)
    response.headers["Location"] = f"{PREFIX}/{job.id}"
    return job_out(job)


class _StartRejected(Exception):
    """Temporal definitively refused the start and no workflow exists for the job."""


class _StartUnconfirmed(Exception):
    """The workflow start could not be confirmed; the job row and media are kept."""


def _workflow_input(job: JobRecord, settings: Settings) -> TranscriptionInput:
    return TranscriptionInput(
        job_id=job.id,
        engine=job.engine,
        language=job.language,
        word_timestamps=job.word_timestamps,
        options=dict(job.options),
        formats=list(job.formats),
        source_url=job.source_url,
        fetch_wall_timeout_sec=settings.fetch_timeout_sec,
    )


def _start_failure_error(job_id: str, detail: str) -> ApiError:
    return ApiError(
        ErrorCode.WORKFLOW_UNAVAILABLE, detail, headers={"Location": f"{PREFIX}/{job_id}"}
    )


async def _ensure_workflow_started(
    job: JobRecord, services: Services, settings: Settings, *, replay: bool
) -> JobRecord:
    """Start a queued job's workflow if needed, returning the current job row.

    The row is re-read before checking status, and again after a replay probe before
    starting; a running-state write in the worker also refuses a queued job whose
    cancellation was requested and any terminal or deleted row, closing the remaining
    read-to-start gap.
    """
    job = await _get_job(services, job.id)
    if job.status != "queued":
        return job
    if job.cancel_requested:
        return job
    if replay:
        try:
            status = await services.workflows.workflow_status(job.workflow_id)
        except Exception as exc:
            latest = await _refresh_start_outcome(services, job)
            if latest is not None:
                return latest
            logger.warning(
                "workflow start unconfirmed for job %s: replay probe failed before start: %s",
                job.id,
                exc,
                exc_info=exc,
            )
            raise _StartUnconfirmed() from exc
        if status is not None:
            return await _get_job(services, job.id)
        job = await _get_job(services, job.id)
        if job.status != "queued" or job.cancel_requested:
            return job
    try:
        await services.workflows.start_transcription(_workflow_input(job, settings))
    except WorkflowStartRejected as exc:
        current, probe_failed = await _probe_failed_start(services, job, exc, rejected=True)
        if current is not None:
            return current
        latest = await _refresh_start_outcome(services, job)
        if latest is not None:
            return latest
        if probe_failed:
            logger.warning(
                "workflow start unconfirmed for job %s: definitive rejection %s but status "
                "probe failed",
                job.id,
                exc,
                exc_info=exc,
            )
            raise _StartUnconfirmed() from exc
        logger.warning(
            "workflow start definitively rejected for job %s: %s", job.id, exc,
            exc_info=exc,
        )
        raise _StartRejected() from exc
    except Exception as exc:
        current, _ = await _probe_failed_start(services, job, exc, rejected=False)
        if current is not None:
            return current
        latest = await _refresh_start_outcome(services, job)
        if latest is not None:
            return latest
        logger.warning(
            "workflow start unconfirmed for job %s: %s", job.id, exc, exc_info=exc
        )
        raise _StartUnconfirmed() from exc
    return await _get_job(services, job.id)


async def _refresh_start_outcome(services: Services, job: JobRecord) -> JobRecord | None:
    latest = await _get_job(services, job.id)
    if latest.status != "queued" or latest.cancel_requested:
        return latest
    return None


async def _probe_failed_start(
    services: Services, job: JobRecord, exc: Exception, *, rejected: bool
) -> tuple[JobRecord | None, bool]:
    """Probe after a failed start.

    Returns `(current_row, probe_failed)`: `current_row` is set when Temporal confirms a
    workflow exists; otherwise `probe_failed` distinguishes an unavailable probe (never
    evidence of absence) from a confirmed absence.
    """
    try:
        status = await services.workflows.workflow_status(job.workflow_id)
    except Exception as probe_exc:
        logger.warning(
            "workflow status probe failed for job %s: %s", job.id, probe_exc, exc_info=probe_exc
        )
        return None, True
    if status is not None:
        logger.warning(
            "workflow start %s for job %s but workflow exists: %s",
            "rejected" if rejected else "failed",
            job.id,
            exc,
            exc_info=exc,
        )
        return await _get_job(services, job.id), False
    return None, False


async def _ensure_started_with_location(
    job: JobRecord, services: Services, settings: Settings, *, replay: bool = True
) -> JobRecord:
    try:
        return await _ensure_workflow_started(job, services, settings, replay=replay)
    except _StartRejected as exc:
        raise _start_failure_error(job.id, "could not start the transcription workflow") from exc
    except _StartUnconfirmed as exc:
        raise _start_failure_error(
            job.id, "workflow start unconfirmed; retry with the same Idempotency-Key"
        ) from exc


@router.post(
    "/from-url",
    response_model=TranscriptionJobOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=protected,
    summary="Submit a media URL for transcription",
    description=(
        "JSON body with a media link; the backend downloads it through its isolated "
        "fetcher service before preparing. Bad URLs (scheme, credentials, length, literal "
        "private IP) are 422 and create no job. The same `Idempotency-Key` and URL return "
        "the original job with 200 and `Idempotent-Replayed: true`; the key with a "
        "different URL is 409. A confirmed rejection or unresolved workflow start keeps the job "
        "and answers 503 `workflow_unavailable` with `Location`; a rejection whose probe finds "
        "the workflow returns 202. Without a configured fetcher "
        "this is 409 `ingestion_disabled`."
    ),
    responses={
        200: {"description": "Idempotent replay of an earlier identical request"},
        **error_responses(
            ErrorCode.VALIDATION_ERROR,
            ErrorCode.INGESTION_DISABLED,
            ErrorCode.ENGINE_DISABLED,
            ErrorCode.UNSUPPORTED_CAPABILITY,
            ErrorCode.IDEMPOTENCY_CONFLICT,
            ErrorCode.ENGINE_UNAVAILABLE,
            ErrorCode.WORKFLOW_UNAVAILABLE,
        ),
    },
)
async def submit_transcription_from_url(
    request: Request,
    response: Response,
    body: FromUrlIn,
    services: ServicesDep,
    settings: SettingsDep,
    idempotency_key: Annotated[
        str | None,
        Header(
            alias="Idempotency-Key",
            max_length=IDEMPOTENCY_KEY_MAX,
            description="Client-chosen key that makes retries of this request safe.",
        ),
    ] = None,
) -> TranscriptionJobOut:
    if not settings.url_ingestion_ready:
        raise ApiError(
            ErrorCode.INGESTION_DISABLED, "URL ingestion is not enabled on this deployment"
        )
    if idempotency_key is not None and not idempotency_key.strip():
        raise ApiError(ErrorCode.VALIDATION_ERROR, "Idempotency-Key must not be empty")
    normalized = normalize_submission_url(body.url)
    fields: dict[str, str] = {"word_timestamps": "true" if body.word_timestamps else "false"}
    for name, value in (
        ("engine", body.engine),
        ("language", body.language),
        ("formats", ",".join(body.formats) if body.formats is not None else None),
        ("options", json.dumps(body.options) if body.options else None),
    ):
        if value:
            fields[name] = value
    parsed = parse_fields(fields)
    if idempotency_key is not None:
        existing = await services.jobs.get_by_idempotency_key(idempotency_key)
        if existing is not None:
            fingerprint = url_fingerprint(normalized, parsed.engine or existing.engine, parsed)
            _check_replay_fingerprint(existing, fingerprint)
            existing = await _ensure_started_with_location(
                existing, services, settings, replay=True
            )
            return _replay(existing, response)
    engine = await resolve_engine(services, parsed.engine)
    fingerprint = url_fingerprint(normalized, engine, parsed)

    await gate_submission(
        services,
        engine,
        language=parsed.language,
        word_timestamps=parsed.word_timestamps,
        options=parsed.options,
    )

    # The source arrives later, through the workflow's fetch_media step; only the URL
    # is stored now, and SourceOut reports the source fields as null until it lands.
    job_id = uuid.uuid4().hex
    try:
        job = await services.jobs.create(
            {
                "id": job_id,
                "workflow_id": transcription_workflow_id(job_id),
                "engine": engine,
                "language": parsed.language,
                "word_timestamps": parsed.word_timestamps,
                "options": parsed.options,
                "formats": list(parsed.formats),
                "idempotency_key": idempotency_key,
                "request_fingerprint": fingerprint,
                "submitted_by": key_fingerprint(presented_key(request)),
                "source_url": body.url.strip()[:MAX_URL_CHARS],
            }
        )
    except DuplicateIdempotencyKey:
        assert idempotency_key is not None
        existing = await services.jobs.get_by_idempotency_key(idempotency_key)
        if existing is None:
            raise
        race_fingerprint = url_fingerprint(normalized, parsed.engine or existing.engine, parsed)
        _check_replay_fingerprint(existing, race_fingerprint)
        existing = await _ensure_started_with_location(existing, services, settings, replay=True)
        return _replay(existing, response)

    job = await _ensure_started_with_location(job, services, settings, replay=False)
    logger.info("accepted URL job %s on engine %s", job.id, engine)
    response.headers["Location"] = f"{PREFIX}/{job.id}"
    return job_out(job)


@router.get("", response_model=TranscriptionJobList, dependencies=protected, summary="List jobs")
async def list_transcriptions(
    services: ServicesDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    status_filter: Annotated[
        Literal["queued", "running", "complete", "failed", "cancelled"] | None,
        Query(alias="status"),
    ] = None,
) -> TranscriptionJobList:
    total, jobs = await services.jobs.recent(limit=limit, offset=offset, status=status_filter)
    return TranscriptionJobList(
        total=total, limit=limit, offset=offset, items=[job_out(j) for j in jobs]
    )


@router.get(
    "/{job_id}",
    response_model=TranscriptionJobOut,
    dependencies=protected,
    summary="Job status and progress (polling)",
    responses=error_responses(ErrorCode.NOT_FOUND),
)
async def get_transcription(job_id: str, services: ServicesDep) -> TranscriptionJobOut:
    return job_out(await _current_job(services, job_id))


@router.post(
    "/{job_id}/cancel",
    response_model=TranscriptionJobOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=protected,
    summary="Cancel a queued or running job",
    description="Returns 202 with `cancel_requested: true`; the job becomes `cancelled` once "
    "its running step stops. Cancelling a finished job is 409 `job_terminal`.",
    responses=error_responses(
        ErrorCode.NOT_FOUND, ErrorCode.JOB_TERMINAL, ErrorCode.WORKFLOW_UNAVAILABLE
    ),
)
async def cancel_transcription(job_id: str, services: ServicesDep) -> TranscriptionJobOut:
    job = await _current_job(services, job_id)
    if job.is_terminal:
        raise ApiError(ErrorCode.JOB_TERMINAL, f"transcription {job_id} is already {job.status}")
    await services.jobs.request_cancel(job_id)
    try:
        found = await services.workflows.cancel(job.workflow_id)
    except Exception as exc:
        raise ApiError(
            ErrorCode.WORKFLOW_UNAVAILABLE, "could not reach the workflow service"
        ) from exc
    if not found:
        await services.jobs.mark(job_id, "cancelled", stage="done")
    return job_out(await _get_job(services, job_id))


@router.delete(
    "/{job_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=protected,
    summary="Delete a finished job and all of its files",
    responses=error_responses(ErrorCode.NOT_FOUND, ErrorCode.JOB_ACTIVE),
)
async def delete_transcription(job_id: str, services: ServicesDep) -> Response:
    job = await _current_job(services, job_id)
    if not job.is_terminal:
        raise ApiError(
            ErrorCode.JOB_ACTIVE, f"transcription {job_id} is {job.status}; cancel it first"
        )
    await services.store.delete_prefix(job_prefix(job_id))
    await services.jobs.delete(job_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/{job_id}/events",
    dependencies=[Depends(require_stream_auth("transcription", "job_id"))],
    response_class=StreamingResponse,
    summary="Stream job progress (Server-Sent Events)",
    description=(
        "Events: `snapshot` (first, current state), `update` (each change, `id` = revision) "
        "and `deleted`. A `: keepalive` comment every 15 s; the stream closes after a terminal "
        "status. On reconnect a new `snapshot` brings the client up to date. Browsers pass "
        "`?sse_token=` from `POST /api/v1/auth/sse-token`."
    ),
    responses={200: {"content": {"text/event-stream": {}}}, **error_responses(ErrorCode.NOT_FOUND)},
)
async def transcription_events(job_id: str, services: ServicesDep) -> StreamingResponse:
    await _current_job(services, job_id)

    async def reconcile() -> None:
        await reconcile_job(services.jobs, services.workflows, job_id)

    stream = job_event_stream(
        services.jobs,
        job_id,
        render=lambda job: job_out(job).model_dump_json(),
        on_idle=reconcile,
    )
    return StreamingResponse(
        stream,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get(
    "/{job_id}/transcript",
    dependencies=protected,
    response_class=FileResponse,
    summary="Download the canonical transcript (JSON)",
    description="Streams the stored canonical transcript (`schema_version` 1.0) from disk.",
    responses={
        200: {"content": {"application/json": {}}},
        **error_responses(ErrorCode.NOT_FOUND, ErrorCode.NOT_COMPLETE),
    },
)
async def get_transcript(job_id: str, services: ServicesDep) -> Response:
    job = await _completed_job(services, job_id)
    artifact = await services.artifacts.get(job_id, kind="transcript", format="json")
    if artifact is None:
        raise not_found("transcript artifact")
    return _file_response(services, artifact, _download_name(job, "json"))


def _segment_out(row: SegmentRecord, include_words: bool) -> SegmentOut:
    return SegmentOut(
        id=row.segment_id,
        index=row.idx,
        start_seconds=row.start_seconds,
        end_seconds=row.end_seconds,
        text=row.text,
        char_start=row.char_start,
        char_end=row.char_end,
        speaker=row.speaker,
        words=(
            [WordOut.model_validate(w) for w in row.words]
            if include_words and row.words is not None
            else None
        ),
    )


@router.get(
    "/{job_id}/segments",
    response_model=SegmentPage,
    dependencies=protected,
    summary="Page through transcript segments, optionally within a time range",
    description="`start_seconds`/`end_seconds` keep segments that overlap the range.",
    responses=error_responses(
        ErrorCode.NOT_FOUND, ErrorCode.NOT_COMPLETE, ErrorCode.VALIDATION_ERROR
    ),
)
async def get_segments(
    job_id: str,
    services: ServicesDep,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    start_seconds: Annotated[float | None, Query(ge=0)] = None,
    end_seconds: Annotated[float | None, Query(ge=0)] = None,
    include_words: bool = True,
) -> SegmentPage:
    if start_seconds is not None and end_seconds is not None and end_seconds <= start_seconds:
        raise ApiError(ErrorCode.VALIDATION_ERROR, "end_seconds must be greater than start_seconds")
    await _completed_job(services, job_id)
    total, rows = await services.segments.page(
        job_id, offset=offset, limit=limit, start_seconds=start_seconds, end_seconds=end_seconds
    )
    next_offset = offset + len(rows) if offset + len(rows) < total else None
    return SegmentPage(
        total=total,
        offset=offset,
        limit=limit,
        next_offset=next_offset,
        items=[_segment_out(r, include_words) for r in rows],
    )


@router.get(
    "/{job_id}/artifacts",
    response_model=list[ArtifactOut],
    dependencies=protected,
    summary="List the transcript artifacts with sizes and SHA-256",
    responses=error_responses(ErrorCode.NOT_FOUND, ErrorCode.NOT_COMPLETE),
)
async def list_artifacts(job_id: str, services: ServicesDep) -> list[ArtifactOut]:
    await _completed_job(services, job_id)
    return [
        ArtifactOut(
            format=a.format,
            content_type=a.content_type,
            size_bytes=a.size_bytes,
            sha256=a.sha256,
            created_at=a.created_at,
            url=f"{PREFIX}/{job_id}/artifacts/{a.format}",
        )
        for a in await services.artifacts.for_job(job_id, kind="transcript")
    ]


@router.get(
    "/{job_id}/artifacts/{fmt}",
    dependencies=protected,
    response_class=FileResponse,
    summary="Download one artifact (json, txt, srt or vtt)",
    description="Served from storage with `ETag` (the SHA-256) and HTTP range support.",
    responses={
        200: {"content": {spec.content_type.split(";")[0]: {} for spec in FORMATS.values()}},
        **error_responses(ErrorCode.NOT_FOUND, ErrorCode.NOT_COMPLETE),
    },
)
async def get_artifact(job_id: str, fmt: ArtifactFormat, services: ServicesDep) -> Response:
    job = await _completed_job(services, job_id)
    artifact = await services.artifacts.get(job_id, kind="transcript", format=fmt)
    if artifact is None:
        raise not_found(f"{fmt} artifact (formats produced: {', '.join(job.formats)})")
    return _file_response(services, artifact, _download_name(job, FORMATS[fmt].extension))
