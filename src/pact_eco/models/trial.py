"""Trial state machine, configuration, plan, and verdict records."""

from __future__ import annotations

from enum import Enum
from typing import Literal

from datetime import datetime, timezone

from pydantic import Field, model_validator

from pact_eco.errors import StateTransitionError, diagnostic
from pact_eco.models.action import ChangeSet, ECOAction
from pact_eco.models.contract import Units
from pact_eco.models.history import WarmStartSummary
from pact_eco.models.base import PactModel, SchemaModel
from pact_eco.models.qor import LookaheadReport, PlanEvaluation
from pact_eco.models.risk import RiskGatePolicy


class TrialStatus(str, Enum):
    CREATED = "CREATED"
    PLANNED = "PLANNED"
    DMSA_L1 = "DMSA_L1"
    DMSA_L2 = "DMSA_L2"
    READY_FOR_IMPLEMENTATION = "READY_FOR_IMPLEMENTATION"
    APPLYING = "APPLYING"
    LEGALIZING = "LEGALIZING"
    ROUTING = "ROUTING"
    EXTRACTING = "EXTRACTING"
    SIGNOFF = "SIGNOFF"
    RESCUE_PENDING = "RESCUE_PENDING"
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    STOPPED = "STOPPED"
    FAILED = "FAILED"
    ABSTAINED = "ABSTAINED"


TERMINAL_STATUSES = {
    TrialStatus.ACCEPTED,
    TrialStatus.REJECTED,
    TrialStatus.STOPPED,
    TrialStatus.FAILED,
    TrialStatus.ABSTAINED,
}

_TRANSITIONS: dict[TrialStatus, set[TrialStatus]] = {
    TrialStatus.CREATED: {TrialStatus.PLANNED, TrialStatus.STOPPED, TrialStatus.FAILED},
    TrialStatus.PLANNED: {
        TrialStatus.DMSA_L1, TrialStatus.ABSTAINED, TrialStatus.STOPPED, TrialStatus.FAILED
    },
    TrialStatus.DMSA_L1: {TrialStatus.DMSA_L2, TrialStatus.STOPPED, TrialStatus.FAILED},
    TrialStatus.DMSA_L2: {
        TrialStatus.READY_FOR_IMPLEMENTATION, TrialStatus.STOPPED, TrialStatus.FAILED
    },
    TrialStatus.READY_FOR_IMPLEMENTATION: {
        TrialStatus.APPLYING, TrialStatus.STOPPED, TrialStatus.FAILED
    },
    TrialStatus.APPLYING: {
        TrialStatus.LEGALIZING, TrialStatus.RESCUE_PENDING, TrialStatus.STOPPED, TrialStatus.FAILED
    },
    TrialStatus.LEGALIZING: {
        TrialStatus.ROUTING, TrialStatus.RESCUE_PENDING, TrialStatus.STOPPED, TrialStatus.FAILED
    },
    TrialStatus.ROUTING: {
        TrialStatus.EXTRACTING, TrialStatus.RESCUE_PENDING, TrialStatus.STOPPED, TrialStatus.FAILED
    },
    TrialStatus.EXTRACTING: {
        TrialStatus.SIGNOFF, TrialStatus.RESCUE_PENDING, TrialStatus.STOPPED, TrialStatus.FAILED
    },
    TrialStatus.SIGNOFF: {TrialStatus.REJECTED, TrialStatus.STOPPED, TrialStatus.FAILED},
    TrialStatus.RESCUE_PENDING: {TrialStatus.DMSA_L2, TrialStatus.STOPPED, TrialStatus.FAILED},
}


def validate_transition(
    current: TrialStatus,
    target: TrialStatus,
    *,
    verifier_authorized: bool = False,
    rescue_flows_used: int = 0,
    max_rescue_flows: int = 1,
) -> None:
    if target == TrialStatus.ACCEPTED:
        if current != TrialStatus.SIGNOFF or not verifier_authorized:
            raise StateTransitionError(
                diagnostic(
                    "PACT-STATE-001",
                    "ACCEPTED requires SIGNOFF and explicit Independent Verifier authorization.",
                    recommended_actions=["Run final signoff and invoke the Independent Verifier."],
                    owner="platform",
                )
            )
        return
    if current in TERMINAL_STATUSES or target not in _TRANSITIONS.get(current, set()):
        raise StateTransitionError(
            diagnostic(
                "PACT-STATE-002",
                f"Illegal trial transition: {current.value} -> {target.value}.",
                evidence={"current": current.value, "target": target.value},
                recommended_actions=["Recover from the last valid checkpoint instead of forcing state."],
                owner="platform",
            )
        )
    if target == TrialStatus.RESCUE_PENDING and rescue_flows_used >= max_rescue_flows:
        raise StateTransitionError(
            diagnostic(
                "PACT-STATE-003",
                "Rescue transition exceeds the configured rescue budget.",
                evidence={"rescue_flows_used": rescue_flows_used, "max": max_rescue_flows},
                recommended_actions=["Stop the trial or start a new explicitly budgeted trial."],
                owner="user",
            )
        )


class TrialTargets(PactModel):
    setup_margin_ps: float = 0.0
    hold_margin_ps: float = 0.0
    near_critical_margin_ps: float = Field(default=20.0, ge=0.0)
    lookahead_margin_ps: float = Field(default=100.0, ge=0.0)


class LocalSoftBudgets(PactModel):
    area_increase_pct: float = Field(default=2.0, ge=0.0)
    total_power_increase_pct: float = Field(default=2.0, ge=0.0)
    buffer_count: int = Field(default=8, ge=0)
    displacement_um: float = Field(default=20.0, ge=0.0)


class PhysicalPolicy(PactModel):
    max_displacement_um: float = Field(default=20.0, ge=0.0)
    excluded_regions: list[str] = Field(default_factory=list)
    physical_fidelity: Literal["L1", "L2"] = "L1"


class DMSAPolicy(PactModel):
    effort: Literal["low", "medium", "high"] = "medium"
    l1_fidelity: str = "calibrated_estimation"
    l2_fidelity: str = "full_combination"
    options: dict[str, str | int | float | bool] = Field(default_factory=dict)


class RescuePolicy(PactModel):
    enabled: bool = True
    max_flows_per_trial: int = Field(default=1, ge=0, le=1)
    allowed_actions: list[str] = Field(default_factory=lambda: ["vt_swap", "sizing"])
    reserve_area_pct: float = Field(default=0.5, ge=0.0)
    reserve_power_pct: float = Field(default=0.5, ge=0.0)
    max_cpu_hours: float = Field(default=0.01, ge=0.0, allow_inf_nan=False)
    max_wall_minutes: float = Field(default=0.1, ge=0.0, allow_inf_nan=False)
    max_disk_gb: float = Field(default=0.005, ge=0.0, allow_inf_nan=False)


class RuntimeBudget(PactModel):
    max_wall_minutes: float = Field(gt=0.0, allow_inf_nan=False)
    max_cpu_hours: float = Field(gt=0.0, allow_inf_nan=False)
    max_dmsa_workers: int = Field(ge=0)


class TrialConfig(SchemaModel):
    trial_id: str
    baseline_id: str
    config_source: str
    seed: int
    targets: TrialTargets = TrialTargets()
    budgets: LocalSoftBudgets = LocalSoftBudgets()
    allowed_methods: list[str]
    physical_policy: PhysicalPolicy = PhysicalPolicy()
    dmsa_policy: DMSAPolicy = DMSAPolicy()
    rescue_policy: RescuePolicy = RescuePolicy()
    risk_policy: RiskGatePolicy = RiskGatePolicy()
    runtime_budget: RuntimeBudget
    model_versions: dict[str, str]


class PlanExplanation(PactModel):
    root_causes: dict[str, str] = Field(default_factory=dict)
    action_summaries: list[str] = Field(default_factory=list)
    prediction_summary: str = ""
    qor_side_effects: dict[str, float] = Field(default_factory=dict)
    alternatives: list[str] = Field(default_factory=list)
    abstain_reasons: list[str] = Field(default_factory=list)


class RepairPlan(SchemaModel):
    plan_id: str
    run_id: str
    trial_id: str
    baseline_id: str
    design_id: str
    config_hash: str
    config_source: str = "default"
    actions: list[ECOAction]
    candidate_actions: list[ECOAction]
    independent_evaluations: list[PlanEvaluation] = Field(default_factory=list)
    combined_l1: PlanEvaluation | None = None
    combined_l2: PlanEvaluation | None = None
    lookahead: LookaheadReport = LookaheadReport()
    change_set: ChangeSet | None = None
    explanation: PlanExplanation = PlanExplanation()
    abstained: bool = False
    abstain_reasons: list[str] = Field(default_factory=list)
    model_versions: dict[str, str]
    warm_start: WarmStartSummary | None = None
    synthetic: Literal[True] = True


class ResidualRecord(SchemaModel):
    residual_id: str
    design_id: str
    scenario_id: str
    action_type: str
    timing_check: str = "setup"
    fidelity: str
    physical_risk_bucket: str
    residual_ps: float
    sample_weight: float = Field(default=1.0, gt=0.0)
    recorded_at: datetime = Field(default_factory=lambda: datetime(2026, 1, 1, tzinfo=timezone.utc))
    source_trial_id: str = "unknown"
    project_family: str = "default"
    units: Units = Units()
    metric_definitions_hash: str = ""
    scenario_signature: str = ""
    tool_version: str = "1.0.0"
    compatible_tool_versions: list[str] = Field(default_factory=lambda: ["1.0.0"])
    violation_structure: str = ""
    eco_config: str = "default"
    action_mix: str = ""
    implementation_state: str = "after_extraction"
    design_features: dict[str, float] = Field(default_factory=dict)
    synthetic: bool


class DistributionEstimate(SchemaModel):
    mean: float
    p05: float
    p50: float
    p95: float
    confidence: float = Field(ge=0.0, le=1.0)
    sample_count: int = Field(ge=0)
    model_version: str


class StopDecision(SchemaModel):
    decision: Literal["continue", "rescue", "stop"]
    reason: str
    probability_valid: float | None = Field(default=None, ge=0.0, le=1.0)
    probability_better_than_incumbent: float | None = Field(default=None, ge=0.0, le=1.0)
    threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    model_version: str | None = None
    shadow_only: bool = True
    checkpoint: str | None = None
    distribution: DistributionEstimate | None = None
    incumbent_present: bool = False


class Verdict(SchemaModel):
    verdict: Literal["ACCEPT", "REJECT"]
    trial_id: str
    signoff_ref: str
    reasons: list[str]
    contract_hash: str
    verifier_version: str
    synthetic: bool


class TrialRecord(SchemaModel):
    run_id: str
    iteration_id: str
    trial_id: str
    plan_id: str | None
    baseline_id: str
    config: TrialConfig
    contract_hash: str
    tool_versions: dict[str, str]
    model_versions: dict[str, str]
    status: TrialStatus = TrialStatus.CREATED
    candidate_count: int = Field(default=0, ge=0)
    internal_iteration_count: int = Field(default=0, ge=0)
    l1_evaluation_refs: list[str] = Field(default_factory=list)
    l2_evaluation_refs: list[str] = Field(default_factory=list)
    actual_actions: list[ECOAction] = Field(default_factory=list)
    checkpoint_qor_refs: list[str] = Field(default_factory=list)
    decision_history: list[StopDecision] = Field(default_factory=list)
    signoff_ref: str | None = None
    verdict: Verdict | None = None
    rollback_complete: bool = False
    censored: bool = False
    rescue_flows_used: int = Field(default=0, ge=0)
    synthetic: bool = True

    def transition_to(self, target: TrialStatus, *, verifier_authorized: bool = False) -> None:
        validate_transition(
            self.status,
            target,
            verifier_authorized=verifier_authorized,
            rescue_flows_used=self.rescue_flows_used,
            max_rescue_flows=self.config.rescue_policy.max_flows_per_trial,
        )
        self.status = target
        if target == TrialStatus.RESCUE_PENDING:
            self.rescue_flows_used += 1

    @model_validator(mode="after")
    def validate_censoring(self) -> "TrialRecord":
        if self.status == TrialStatus.STOPPED and not self.signoff_ref and not self.censored:
            raise ValueError("stopped trial without final signoff must set censored=true")
        if self.verdict and self.verdict.verdict == "ACCEPT" and self.status != TrialStatus.ACCEPTED:
            raise ValueError("ACCEPT verdict requires ACCEPTED state set by Verifier")
        return self


class RunSummary(SchemaModel):
    run_id: str
    seed: int
    config_hash: str
    execution_backend: str = "local_mock"
    status: Literal["SUCCEEDED", "NO_CLEAN_INCUMBENT", "FAILED", "RECOVERED", "PLAN_ONLY"] = "SUCCEEDED"
    trial_ids: list[str]
    accepted_trial_id: str | None = None
    planned_trial_count: int = Field(default=0, ge=0)
    dynamic_trials_consumed: int = Field(default=0, ge=0)
    skipped_trial_count: int = Field(default=0, ge=0)
    total_trials_consumed: int = Field(ge=0)
    total_cpu_hours: float = Field(default=0.0, ge=0.0)
    wall_minutes: float = Field(default=0.0, ge=0.0)
    saved_compute_cpu_hours: float = Field(default=0.0, ge=0.0)
    eco_flow_count: int = Field(default=0, ge=0)
    rollback_count: int = Field(default=0, ge=0)
    orphan_job_count: int = Field(default=0, ge=0)
    real_license_count: int = Field(default=0, ge=0)
    peak_parallel_trials: int = Field(default=0, ge=0)
    peak_machine_count: int = Field(default=0, ge=0)
    active_lease_count: int = Field(default=0, ge=0)
    expired_lease_count: int = Field(default=0, ge=0)
    resource_rejection_count: int = Field(default=0, ge=0)
    degradation_count: int = Field(default=0, ge=0)
    queue_minutes: float = Field(default=0.0, ge=0.0)
    disk_usage_gb: float = Field(default=0.0, ge=0.0)
    estimated_cpu_hours: float = Field(default=0.0, ge=0.0)
    estimated_wall_minutes: float = Field(default=0.0, ge=0.0)
    estimated_disk_gb: float = Field(default=0.0, ge=0.0)
    stop_reason: str | None = None
    baseline_artifact_hash: str
    synthetic: bool
