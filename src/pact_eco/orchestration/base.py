"""Environment-neutral FlowOrchestratorAdapter protocol."""

from __future__ import annotations

from typing import Protocol

from pact_eco.artifacts.refs import ArtifactRef
from pact_eco.models.events import DiagnosticReport
from pact_eco.models.orchestration import (
    ExecutionReceipt,
    FlowHandle,
    FlowObservation,
    FlowRequest,
    OrchestratorCapabilities,
)


class FlowOrchestratorAdapter(Protocol):
    def discover_capabilities(self) -> OrchestratorCapabilities: ...

    def validate_request(self, request: FlowRequest) -> DiagnosticReport: ...

    def submit(self, request: FlowRequest) -> FlowHandle: ...

    def get_status(self, handle: FlowHandle) -> str: ...

    def get_observation(self, handle: FlowHandle, checkpoint: str) -> FlowObservation: ...

    def list_artifacts(self, handle: FlowHandle) -> list[ArtifactRef]: ...

    def get_execution_receipt(self, handle: FlowHandle) -> ExecutionReceipt: ...

    def get_queue_minutes(self, handle: FlowHandle) -> float: ...

    def heartbeat(self, handle: FlowHandle) -> None: ...

    def cancel(self, handle: FlowHandle, reason: str) -> str: ...

    def resume(self, handle: FlowHandle, checkpoint: str) -> FlowHandle: ...

    def release(self, handle: FlowHandle) -> None: ...
