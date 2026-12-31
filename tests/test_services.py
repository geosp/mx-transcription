"""`TemporalGateway` classifies start RPC errors at the Temporal contract seam (D3)."""

from __future__ import annotations

from typing import Any

import pytest
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

from mx_transcription.api.services import TemporalGateway, WorkflowStartRejected
from mx_transcription.workers.types import TranscriptionInput

JOB = TranscriptionInput(job_id="job-1", engine="faster-whisper")


class FailingClient:
    def __init__(self, error: Exception) -> None:
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def start_workflow(self, *args: Any, **kwargs: Any) -> None:
        self.calls.append({"args": args, "kwargs": kwargs})
        raise self.error


@pytest.mark.parametrize(
    "status",
    [
        RPCStatusCode.INVALID_ARGUMENT,
        RPCStatusCode.UNAUTHENTICATED,
        RPCStatusCode.PERMISSION_DENIED,
        RPCStatusCode.NOT_FOUND,
        RPCStatusCode.FAILED_PRECONDITION,
    ],
)
async def test_temporal_gateway_raises_rejected_for_definitive_statuses(
    status: RPCStatusCode,
) -> None:
    client = FailingClient(RPCError("refused", status, b""))
    gateway = TemporalGateway(client)  # type: ignore[arg-type]
    with pytest.raises(WorkflowStartRejected):
        await gateway.start_transcription(JOB)
    assert client.calls and client.calls[0]["kwargs"]["id"] == "transcription-job-1"


@pytest.mark.parametrize(
    "error",
    [
        RPCError("already exists", RPCStatusCode.ALREADY_EXISTS, b""),
        RPCError("temporal down", RPCStatusCode.UNAVAILABLE, b""),
        RPCError("timed out", RPCStatusCode.DEADLINE_EXCEEDED, b""),
        RPCError("resource exhausted", RPCStatusCode.RESOURCE_EXHAUSTED, b""),
        RPCError("aborted", RPCStatusCode.ABORTED, b""),
        RPCError("cancelled", RPCStatusCode.CANCELLED, b""),
        RPCError("unknown", RPCStatusCode.UNKNOWN, b""),
        RPCError("internal", RPCStatusCode.INTERNAL, b""),
        RPCError("data loss", RPCStatusCode.DATA_LOSS, b""),
        WorkflowAlreadyStartedError("transcription-job-1", "TranscriptionWorkflow"),
    ],
)
async def test_temporal_gateway_propagates_uncertain_failures_unchanged(error: Exception) -> None:
    client = FailingClient(error)
    gateway = TemporalGateway(client)  # type: ignore[arg-type]
    with pytest.raises(type(error)) as caught:
        await gateway.start_transcription(JOB)
    assert caught.value is error
