"""Mock asynchronous ISF contract adapter; contains no internal ISF API assumptions."""

from __future__ import annotations

from pact_eco.errors import (
    AdapterNotConfiguredError,
    ArtifactIntegrityError,
    ResourceError,
    StateTransitionError,
    diagnostic,
)
from pact_eco.models.events import DiagnosticReport
from pact_eco.models.orchestration import FlowHandle, FlowObservation, FlowRequest, OrchestratorCapabilities
from pact_eco.orchestration.local import LocalOrchestrator, observation_hash


class MockISFAdapter(LocalOrchestrator):
    backend = "mock_isf"

    def __init__(
        self,
        *,
        queue_timeout: bool = False,
        license_unavailable: bool = False,
        missing_capabilities: list[str] | None = None,
        unknown_terminal: bool = False,
        queue_delay_minutes: float = 0.0,
    ) -> None:
        super().__init__(queue_delay_minutes=queue_delay_minutes)
        self.queue_timeout = queue_timeout
        self.license_unavailable = license_unavailable
        self.missing_capabilities = missing_capabilities or []
        self.unknown_terminal = unknown_terminal
        self.callback_results: list[str] = []

    def discover_capabilities(self) -> OrchestratorCapabilities:
        capabilities = super().discover_capabilities()
        capabilities.backend = self.backend
        capabilities.missing_capabilities = sorted(self.missing_capabilities)
        return capabilities

    def submit(self, request: FlowRequest) -> FlowHandle:
        if self.missing_capabilities:
            raise AdapterNotConfiguredError(
                diagnostic(
                    "PACT-CAP-002",
                    "MockISF capabilities are missing; no job was submitted.",
                    evidence={"missing_capabilities": self.missing_capabilities},
                    recommended_actions=["Use a complete MockISF profile or downgrade to plan-only."],
                    owner="platform",
                )
            )
        if self.queue_timeout:
            raise ResourceError(
                diagnostic(
                    "PACT-RESOURCE-001",
                    "MockISF queue exceeded wall-time budget before execution.",
                    recommended_actions=["Exit by budget or explicitly request a larger wall-time allowance."],
                    impact={"local_reservation": "released", "remote_apply": "not_started"},
                    owner="user",
                )
            )
        if self.license_unavailable:
            raise ResourceError(
                diagnostic(
                    "PACT-RESOURCE-002",
                    "MockISF reports no permitted license token for this request.",
                    recommended_actions=["Use plan-only before implementation or wait for explicit budget availability."],
                    impact={"remote_apply": "not_started"},
                    owner="user",
                )
            )
        handle = super().submit(request)
        if self.unknown_terminal:
            self.jobs[handle.job_id].handle.status = "TERMINAL_UNKNOWN"
            self.jobs[handle.job_id].reconciliation_required = True
        return self.jobs[handle.job_id].handle.model_copy(deep=True)

    def inject_callback(self, handle: FlowHandle, observation: FlowObservation) -> str:
        job = self._job(handle.job_id)
        for existing in job.observations:
            if existing.observation_id == observation.observation_id or existing.sequence == observation.sequence:
                if existing.event_hash == observation.event_hash and observation_hash(observation) == observation.event_hash:
                    self.callback_results.append("duplicate")
                    return "duplicate"
                raise ArtifactIntegrityError(
                    diagnostic(
                        "PACT-DATA-013",
                        "Conflicting callback reused an event identity or sequence.",
                        evidence={"job_id": handle.job_id, "sequence": observation.sequence},
                        recommended_actions=["Pause and reconcile the callback stream."],
                        owner="platform",
                    )
                )
        if observation_hash(observation) != observation.event_hash:
            raise ArtifactIntegrityError(
                diagnostic(
                    "PACT-DATA-014",
                    "Callback event hash mismatch.",
                    evidence={"job_id": handle.job_id, "event_id": observation.observation_id},
                    owner="platform",
                )
            )
        expected = max((event.sequence for event in job.observations), default=-1) + 1
        if observation.sequence != expected:
            if not job.request.callback_policy.allow_out_of_order:
                job.handle.status = "PAUSED"
                report = DiagnosticReport(
                    error_code="PACT-STATE-016",
                    summary="Out-of-order callback paused state advancement.",
                    trial_id=job.request.trial_id,
                    evidence={"expected_sequence": expected, "received_sequence": observation.sequence},
                    impact={"state_advanced": False},
                    recommended_actions=["Reconcile missing events before resume."],
                    can_resume=True,
                    owner="platform",
                )
                job.diagnostics.append(report)
                self.callback_results.append("paused")
                return "paused"
            job.observations.append(observation.model_copy(deep=True))
            job.observations.sort(key=lambda event: (event.sequence, event.observation_id))
        else:
            job.observations.append(observation.model_copy(deep=True))
        job.handle.status = "CHECKPOINT_READY"
        self.callback_results.append("accepted")
        return "accepted"
