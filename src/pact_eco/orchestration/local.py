"""Deterministic LocalOrchestrator with idempotency and terminal-state accounting."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable

from pact_eco.artifacts.refs import ArtifactRef
from pact_eco.errors import ArtifactIntegrityError, StateTransitionError, diagnostic
from pact_eco.models.events import DiagnosticReport
from pact_eco.models.orchestration import (
    ExecutionReceipt,
    FlowHandle,
    FlowObservation,
    FlowRequest,
    FlowStageSpec,
    OrchestratorCapabilities,
)
from pact_eco.utils.ids import stable_digest, stable_id

StageHandler = Callable[[FlowStageSpec, FlowRequest], FlowObservation]
CancelHandler = Callable[[str, str], None]
TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED", "TERMINAL_UNKNOWN"}


def observation_hash(observation: FlowObservation) -> str:
    return stable_digest(observation.model_dump(mode="json", exclude={"event_hash"}))


def make_observation(
    job_id: str,
    stage_id: str,
    sequence: int,
    checkpoint: str,
    qor: dict[str, float] | None = None,
    artifact_refs: list[str] | None = None,
) -> FlowObservation:
    observation = FlowObservation(
        observation_id=stable_id("flowobs", job_id, stage_id, sequence, checkpoint),
        job_id=job_id,
        stage_id=stage_id,
        sequence=sequence,
        timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=sequence),
        checkpoint=checkpoint,
        qor=qor or {},
        artifact_refs=artifact_refs or [],
        event_hash="0" * 64,
        synthetic=True,
    )
    observation.event_hash = observation_hash(observation)
    return observation


@dataclass
class _FlowJob:
    request: FlowRequest
    handle: FlowHandle
    stage_index: int = 0
    observations: list[FlowObservation] = field(default_factory=list)
    artifacts: list[ArtifactRef] = field(default_factory=list)
    heartbeat_count: int = 0
    released: bool = False
    reconciliation_required: bool = False
    queue_minutes: float = 0.0
    diagnostics: list[DiagnosticReport] = field(default_factory=list)


class LocalOrchestrator:
    backend = "local"

    def __init__(self, *, queue_delay_minutes: float = 0.0) -> None:
        self.queue_delay_minutes = queue_delay_minutes
        self.jobs: dict[str, _FlowJob] = {}
        self.idempotency: dict[str, str] = {}
        self.handlers: dict[str, StageHandler] = {}
        self.cancel_handlers: dict[str, CancelHandler] = {}
        self.submit_count = 0
        self.stage_execution_counts: dict[str, int] = {}
        self.unknown_on_cancel = False

    def register_handler(self, stage_type: str, handler: StageHandler) -> None:
        self.handlers[stage_type] = handler

    def register_cancel_handler(self, job_id: str, handler: CancelHandler) -> None:
        self.cancel_handlers[job_id] = handler

    def discover_capabilities(self) -> OrchestratorCapabilities:
        return OrchestratorCapabilities(
            backend=self.backend,
            asynchronous_submit=True,
            checkpoints=["after_apply", "after_legalization", "after_route", "after_extraction", "after_signoff"],
            idempotency=True,
            cancel=True,
            resume=True,
            heartbeat=True,
            artifact_hash_verification=True,
            reconciliation=True,
            queue_timeout=True,
            supported_stages=["ECO_APPLY", "LEGALIZE", "ROUTE", "EXTRACT", "SIGNOFF"],
        )

    def validate_request(self, request: FlowRequest) -> DiagnosticReport:
        issues = []
        stage_ids = [stage.stage_id for stage in request.stages]
        if len(stage_ids) != len(set(stage_ids)):
            issues.append("duplicate stage_id")
        if not request.stages:
            issues.append("empty stages")
        if set(request.checkpoint_map.values()) - set(stage_ids):
            issues.append("checkpoint_map references an unknown stage")
        if request.labels.get("synthetic") is not True and self.backend != "isf":
            issues.append("local/mock_isf requests require synthetic=true")
        return DiagnosticReport(
            error_code="PACT-CAP-000",
            summary="FlowRequest validated" if not issues else "FlowRequest validation failed",
            evidence={"valid": not issues, "issues": issues},
            recommended_actions=[] if not issues else ["Correct the neutral FlowRequest before submit."],
            owner="platform",
        )

    def submit(self, request: FlowRequest) -> FlowHandle:
        validation = self.validate_request(request)
        if not validation.evidence["valid"]:
            raise StateTransitionError(validation)
        if request.idempotency_key in self.idempotency:
            job = self.jobs[self.idempotency[request.idempotency_key]]
            if stable_digest(job.request.model_dump(mode="json")) != stable_digest(request.model_dump(mode="json")):
                raise StateTransitionError(
                    diagnostic(
                        "PACT-STATE-004",
                        "Idempotency key was reused with a different FlowRequest.",
                        evidence={"idempotency_key": request.idempotency_key},
                        recommended_actions=["Use a new attempt key or the original request payload."],
                        owner="platform",
                    )
                )
            return job.handle.model_copy(deep=True)
        job_id = stable_id("flowjob", request.request_id, request.idempotency_key)
        handle = FlowHandle(
            handle_id=stable_id("handle", job_id),
            request_id=request.request_id,
            idempotency_key=request.idempotency_key,
            backend=self.backend,
            job_id=job_id,
            status="QUEUED",
        )
        self.jobs[job_id] = _FlowJob(
            request=request.model_copy(deep=True),
            handle=handle,
            queue_minutes=self.queue_delay_minutes,
        )
        self.idempotency[request.idempotency_key] = job_id
        self.submit_count += 1
        return handle.model_copy(deep=True)

    def execute_next(self, handle: FlowHandle) -> FlowObservation:
        job = self._job(handle.job_id)
        self._ensure_executable(job)
        if job.stage_index >= len(job.request.stages):
            job.handle.status = "SUCCEEDED"
            return job.observations[-1]
        stage = job.request.stages[job.stage_index]
        if stage.stage_type not in self.handlers:
            job.handle.status = "FAILED"
            raise StateTransitionError(
                diagnostic(
                    "PACT-CAP-003",
                    f"No handler registered for stage {stage.stage_type}.",
                    evidence={"job_id": job.handle.job_id},
                    recommended_actions=["Register a neutral stage handler or abstain from this run."],
                    owner="platform",
                )
            )
        job.handle.status = "RUNNING"
        try:
            observation = self.handlers[stage.stage_type](stage, job.request)
            observation = observation.model_copy(
                update={
                    "job_id": job.handle.job_id,
                    "stage_id": stage.stage_id,
                    "sequence": len(job.observations),
                }
            )
            observation.event_hash = observation_hash(observation)
            job.observations.append(observation)
            job.stage_index += 1
            key = f"{job.handle.job_id}/{stage.stage_id}"
            self.stage_execution_counts[key] = self.stage_execution_counts.get(key, 0) + 1
            job.handle.status = "SUCCEEDED" if job.stage_index == len(job.request.stages) else "CHECKPOINT_READY"
            return observation.model_copy(deep=True)
        except Exception:
            job.handle.status = "FAILED"
            raise

    def execute_all(self, handle: FlowHandle) -> list[FlowObservation]:
        observations = []
        while self.get_status(handle) not in TERMINAL:
            observations.append(self.execute_next(handle))
        if self.get_status(handle) != "SUCCEEDED":
            raise StateTransitionError(
                diagnostic(
                    "PACT-STATE-005",
                    f"Flow ended in {self.get_status(handle)} rather than SUCCEEDED.",
                    evidence={"job_id": handle.job_id},
                    owner="platform",
                )
            )
        return observations

    def get_status(self, handle: FlowHandle) -> str:
        return self._job(handle.job_id).handle.status

    def next_stage(self, handle: FlowHandle) -> FlowStageSpec | None:
        job = self._job(handle.job_id)
        if job.stage_index >= len(job.request.stages):
            return None
        stage = job.request.stages[job.stage_index].model_copy(deep=True)
        return stage

    def get_observation(self, handle: FlowHandle, checkpoint: str) -> FlowObservation:
        job = self._job(handle.job_id)
        for observation in job.observations:
            if observation.checkpoint == checkpoint:
                if observation_hash(observation) != observation.event_hash:
                    raise ArtifactIntegrityError(
                        diagnostic(
                            "PACT-DATA-012",
                            "Checkpoint event hash mismatch; observation refused.",
                            evidence={"job_id": handle.job_id, "checkpoint": checkpoint},
                            owner="platform",
                        )
                    )
                return observation.model_copy(deep=True)
        raise StateTransitionError(
            diagnostic(
                "PACT-STATE-006",
                f"Checkpoint {checkpoint} is not available.",
                evidence={"job_id": handle.job_id},
                owner="platform",
            )
        )

    def register_artifacts(self, handle: FlowHandle, artifacts: list[ArtifactRef]) -> None:
        self._job(handle.job_id).artifacts.extend(artifact.model_copy(deep=True) for artifact in artifacts)

    def list_artifacts(self, handle: FlowHandle) -> list[ArtifactRef]:
        return [artifact.model_copy(deep=True) for artifact in self._job(handle.job_id).artifacts]

    def get_execution_receipt(self, handle: FlowHandle) -> ExecutionReceipt:
        job = self._job(handle.job_id)
        complete = job.handle.status == "SUCCEEDED"
        return ExecutionReceipt(
            receipt_id=stable_id("receipt", job.handle.job_id, job.stage_index),
            request_id=job.request.request_id,
            job_id=job.handle.job_id,
            flow_name="synthetic_local_eco" if self.backend == "local" else "synthetic_async_eco",
            tool_versions={"orchestrator": "1.0.0", "eda": "mock-1.0.0"},
            parameters_hash=stable_digest(job.request.model_dump(mode="json")),
            artifact_refs=[artifact.artifact_id for artifact in job.artifacts],
            actual_usage={
                "stages_completed": float(job.stage_index),
                "apply_executions": float(sum(
                    count for key, count in self.stage_execution_counts.items()
                    if key.startswith(f"{job.handle.job_id}/") and key.endswith("/apply")
                )),
                "real_licenses": 0.0,
                "queue_minutes": job.queue_minutes,
                "cpu_hours": job.stage_index * 0.01,
                "wall_minutes": job.stage_index * 0.1,
            },
            complete=complete,
            synthetic=True,
        )

    def get_queue_minutes(self, handle: FlowHandle) -> float:
        return self._job(handle.job_id).queue_minutes

    def heartbeat(self, handle: FlowHandle) -> None:
        self._job(handle.job_id).heartbeat_count += 1

    def cancel(self, handle: FlowHandle, reason: str) -> str:
        job = self._job(handle.job_id)
        if self.unknown_on_cancel:
            job.handle.status = "TERMINAL_UNKNOWN"
            job.reconciliation_required = True
            return job.handle.status
        job.handle.status = "CANCELLED"
        if handle.job_id in self.cancel_handlers:
            self.cancel_handlers[handle.job_id](handle.job_id, reason)
        return job.handle.status

    def resume(self, handle: FlowHandle, checkpoint: str) -> FlowHandle:
        job = self._job(handle.job_id)
        if job.handle.status == "TERMINAL_UNKNOWN":
            raise StateTransitionError(
                diagnostic(
                    "PACT-STATE-007",
                    "TERMINAL_UNKNOWN requires reconciliation before resume.",
                    evidence={"job_id": handle.job_id},
                    recommended_actions=["Confirm remote state; do not repeat apply blindly."],
                    owner="platform",
                )
            )
        stage_id = job.request.checkpoint_map.get(checkpoint)
        if not stage_id:
            raise ValueError(f"Unknown checkpoint {checkpoint}")
        matching = [obs for obs in job.observations if obs.checkpoint == checkpoint]
        if matching:
            self.get_observation(handle, checkpoint)
        stage_index = next(index for index, stage in enumerate(job.request.stages) if stage.stage_id == stage_id)
        job.stage_index = stage_index + 1
        job.handle.status = "PAUSED"
        job.reconciliation_required = False
        return job.handle.model_copy(deep=True)

    def release(self, handle: FlowHandle) -> None:
        job = self._job(handle.job_id)
        if job.handle.status == "TERMINAL_UNKNOWN":
            job.reconciliation_required = True
            return
        job.released = True

    def reconcile(self) -> dict[str, object]:
        unknown = sorted(
            job.handle.job_id for job in self.jobs.values()
            if job.handle.status == "TERMINAL_UNKNOWN" and not job.released
        )
        active = sorted(
            job.handle.job_id for job in self.jobs.values()
            if job.handle.status not in TERMINAL and not job.released
        )
        return {
            "terminal_unknown_job_ids": unknown,
            "active_job_ids": active,
            "reconciliation_required": bool(unknown or active),
            "released_job_ids": sorted(job.handle.job_id for job in self.jobs.values() if job.released),
        }

    def confirm_release(self, handle: FlowHandle) -> None:
        job = self._job(handle.job_id)
        job.released = True
        job.reconciliation_required = False

    @property
    def active_job_ids(self) -> list[str]:
        return self.reconcile()["active_job_ids"]

    def _job(self, job_id: str) -> _FlowJob:
        if job_id not in self.jobs:
            raise StateTransitionError(
                diagnostic(
                    "PACT-STATE-008",
                    f"Unknown flow job {job_id}; reconciliation is required.",
                    recommended_actions=["Recover from persisted request and receipt records."],
                    owner="platform",
                )
            )
        return self.jobs[job_id]

    @staticmethod
    def _ensure_executable(job: _FlowJob) -> None:
        if job.handle.status == "TERMINAL_UNKNOWN":
            raise StateTransitionError(
                diagnostic(
                    "PACT-STATE-009",
                    "Cannot execute an unknown-terminal flow; reconcile before retry.",
                    evidence={"job_id": job.handle.job_id},
                    owner="platform",
                )
            )
        if job.handle.status in {"FAILED", "CANCELLED", "SUCCEEDED"}:
            if job.handle.status == "SUCCEEDED" and job.stage_index >= len(job.request.stages):
                return
            raise StateTransitionError(
                diagnostic(
                    "PACT-STATE-015",
                    f"Cannot execute from terminal status {job.handle.status}.",
                    evidence={"job_id": job.handle.job_id},
                    owner="platform",
                )
            )
