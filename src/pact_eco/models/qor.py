"""Timing metrics, plan evaluation, and signoff result schemas."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from pact_eco.models.action import ECOAction, PredictionInterval
from pact_eco.models.base import PactModel, SchemaModel
from pact_eco.models.manifest import ScenarioSlacks


class TimingMetrics(PactModel):
    margin_ps: float = 0.0
    wns_ps: float = 0.0
    tns_ps: float = 0.0
    nvp: int = 0

    @classmethod
    def from_slacks(cls, slacks: list[float], margin_ps: float = 0.0) -> "TimingMetrics":
        if not slacks:
            return cls(margin_ps=margin_ps)
        shifted = [slack - margin_ps for slack in slacks]
        return cls(
            margin_ps=margin_ps,
            wns_ps=min(shifted),
            tns_ps=sum(min(slack, 0.0) for slack in shifted),
            nvp=sum(slack < 0.0 for slack in shifted),
        )


class QoRSideEffects(PactModel):
    area_increase_pct: float = Field(default=0.0, ge=0.0)
    total_power_increase_pct: float = Field(default=0.0, ge=0.0)
    leakage_power_increase_pct: float = Field(default=0.0, ge=0.0)
    dynamic_power_increase_pct: float = Field(default=0.0, ge=0.0)
    buffer_count: int = Field(default=0, ge=0)
    displacement_um: float = Field(default=0.0, ge=0.0)
    new_drc_violations: int = Field(default=0, ge=0)
    eco_flow_count: int = Field(default=1, ge=0)


class LookaheadReport(PactModel):
    v0_endpoint_ids: list[str] = Field(default_factory=list)
    v1_endpoint_ids: list[str] = Field(default_factory=list)
    v2_endpoint_ids: list[str] = Field(default_factory=list)
    protected_endpoint_ids: list[str] = Field(default_factory=list)
    v2_risks: dict[str, float] = Field(default_factory=dict)


class PlanEvaluation(SchemaModel):
    evaluation_id: str
    plan_id: str
    fidelity: Literal["L1", "L2"]
    predicted_slacks: dict[str, dict[str, ScenarioSlacks]]
    timing: dict[str, dict[str, TimingMetrics]]
    side_effects: QoRSideEffects = QoRSideEffects()
    total_interaction_penalty_ps: float = Field(default=0.0, ge=0.0)
    prediction_interval: PredictionInterval
    lookahead: LookaheadReport = LookaheadReport()
    hard_constraint_violations: list[str] = Field(default_factory=list)
    soft_budget_violations: list[str] = Field(default_factory=list)
    passed: bool
    information_release: list[str]
    alternative_action_ids: list[str] = Field(default_factory=list)
    synthetic: Literal[True] = True


class CheckpointObservation(SchemaModel):
    observation_id: str
    job_id: str
    checkpoint: Literal[
        "after_apply", "after_legalization", "after_route", "after_extraction", "after_signoff"
    ]
    released_checkpoints: list[str]
    action_fidelity: list[ECOAction] = Field(default_factory=list)
    side_effects: QoRSideEffects | None = None
    partial_qor: dict[str, float] = Field(default_factory=dict)
    residual_summary: dict[str, float] = Field(default_factory=dict)
    complete: bool = False
    synthetic: Literal[True] = True


class PreflightReport(SchemaModel):
    accepted: bool
    issues: list[str] = Field(default_factory=list)
    required_capabilities: list[str] = Field(default_factory=list)
    synthetic: Literal[True] = True


class SignoffResult(SchemaModel):
    signoff_id: str
    trial_id: str
    complete: bool
    scenario_set_hash: str
    metric_definitions_hash: str
    predicted_slacks: dict[str, dict[str, ScenarioSlacks]]
    timing: dict[str, dict[str, TimingMetrics]]
    side_effects: QoRSideEffects
    tool_provenance: dict[str, str]
    synthetic: bool
