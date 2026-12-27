"""Environment-neutral asynchronous orchestration schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from pact_eco.models.base import PactModel, SchemaModel


class FlowStageSpec(PactModel):
    stage_id: str
    stage_type: Literal["ECO_APPLY", "LEGALIZE", "ROUTE", "EXTRACT", "SIGNOFF"]
    input_refs: list[str]
    output_requirements: list[str]
    attempt: int = Field(default=0, ge=0)


class CallbackPolicy(PactModel):
    events: list[str]
    allow_out_of_order: bool = False


class FlowRequest(SchemaModel):
    request_id: str
    run_id: str
    trial_id: str
    plan_id: str
    idempotency_key: str
    baseline_ref: str
    change_set_ref: str
    contract_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    stages: list[FlowStageSpec]
    checkpoint_map: dict[str, str]
    resource_policy_ref: str
    callback_policy: CallbackPolicy
    labels: dict[str, bool]


class FlowHandle(SchemaModel):
    handle_id: str
    request_id: str
    idempotency_key: str
    backend: Literal["local", "mock_isf", "isf"]
    job_id: str
    status: Literal[
        "SUBMITTED", "QUEUED", "RUNNING", "CHECKPOINT_READY", "SUCCEEDED", "FAILED",
        "CANCELLED", "PAUSED", "TERMINAL_UNKNOWN"
    ]


class FlowObservation(SchemaModel):
    observation_id: str
    job_id: str
    stage_id: str
    sequence: int = Field(ge=0)
    timestamp: datetime
    checkpoint: str
    qor: dict[str, float] = Field(default_factory=dict)
    artifact_refs: list[str] = Field(default_factory=list)
    event_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    synthetic: bool


class ExecutionReceipt(SchemaModel):
    receipt_id: str
    request_id: str
    job_id: str
    flow_name: str
    tool_versions: dict[str, str]
    parameters_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    artifact_refs: list[str]
    actual_usage: dict[str, float] = Field(default_factory=dict)
    complete: bool
    synthetic: bool


class OrchestratorCapabilities(SchemaModel):
    backend: str
    asynchronous_submit: bool
    checkpoints: list[str]
    idempotency: bool
    cancel: bool
    resume: bool
    heartbeat: bool
    artifact_hash_verification: bool
    reconciliation: bool
    queue_timeout: bool
    supported_stages: list[str]
    missing_capabilities: list[str] = Field(default_factory=list)
