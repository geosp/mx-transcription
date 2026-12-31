"""A `WorkflowGateway` that records calls instead of talking to Temporal."""

from __future__ import annotations

from dataclasses import dataclass, field

from mx_transcription.api.services import WorkflowStartRejected
from mx_transcription.workers.types import TranscriptionInput, transcription_workflow_id


@dataclass
class RecordingGateway:
    started: list[TranscriptionInput] = field(default_factory=list)
    start_attempts: list[TranscriptionInput] = field(default_factory=list)
    cancelled: list[str] = field(default_factory=list)
    statuses: dict[str, str | None] = field(default_factory=dict)
    fail_start: bool = False
    reject_start: bool = False
    unreachable: bool = False

    async def start_transcription(self, job: TranscriptionInput) -> None:
        self.start_attempts.append(job)
        if self.fail_start:
            raise RuntimeError("temporal is down")
        if self.reject_start:
            raise WorkflowStartRejected("definitively rejected")
        workflow_id = transcription_workflow_id(job.job_id)
        if workflow_id in self.statuses:
            raise RuntimeError(f"workflow {workflow_id} already exists")
        self.started.append(job)
        self.statuses[workflow_id] = "RUNNING"

    async def cancel(self, workflow_id: str) -> bool:
        if self.unreachable:
            raise RuntimeError("temporal is down")
        if workflow_id not in self.statuses:
            return False
        self.cancelled.append(workflow_id)
        return True

    async def workflow_status(self, workflow_id: str) -> str | None:
        if self.unreachable:
            raise RuntimeError("temporal is down")
        return self.statuses.get(workflow_id)

    async def check(self) -> None:
        if self.unreachable:
            raise RuntimeError("temporal is down")
