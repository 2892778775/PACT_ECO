"""Physical DRC and IR-drop risk gate contracts.

These schemas deliberately exclude timing DRVs, which remain owned by PTDMSA.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from pact_eco.models.base import PactModel, SchemaModel


RiskDomain = Literal["physical_drc", "static_ir", "dynamic_ir"]
RiskDecision = Literal["continue", "stop", "abstain"]
RiskGate = Literal["after_dmsa_l2", "after_route"]


class RiskGatePolicy(PactModel):
    mode: Literal["off", "shadow", "enforce"] = "shadow"
    post_route_enabled: bool = True
    stop_threshold: float = Field(default=0.8, ge=0.0, le=1.0)
    min_confidence: float = Field(default=0.6, ge=0.0, le=1.0)
    physical_drc_model_version: str = "mock-physical-drc-heuristic-v1"
    static_ir_model_version: str = "mock-static-ir-heuristic-v1"
    dynamic_ir_model_version: str = "mock-dynamic-ir-heuristic-v1"


class RiskFeatureVector(PactModel):
    """Public synthetic features; none are hidden signoff outcomes."""

    physical_drc_risk: float = Field(default=0.0, ge=0.0, le=1.0)
    static_ir_drop_risk: float = Field(default=0.0, ge=0.0, le=1.0)
    dynamic_ir_drop_risk: float = Field(default=0.0, ge=0.0, le=1.0)
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    feature_version: str = "synthetic-risk-features-v1"


class RiskGateFeatures(PactModel):
    candidate: RiskFeatureVector = RiskFeatureVector()
    post_route: RiskFeatureVector | None = None


class RiskAssessment(PactModel):
    domain: RiskDomain
    risk_score: float = Field(ge=0.0, le=1.0)
    confidence: float = Field(ge=0.0, le=1.0)
    decision: RiskDecision
    reasons: list[str] = Field(default_factory=list)
    model_version: str
    threshold: float = Field(ge=0.0, le=1.0)
    observed_violation_count: int | None = Field(default=None, ge=0)
    synthetic: Literal[True] = True


class RiskReport(SchemaModel):
    report_id: str
    trial_id: str
    gate: RiskGate
    attempt: int = Field(default=0, ge=0)
    mode: Literal["off", "shadow", "enforce"]
    decision: RiskDecision
    enforced: bool = False
    reasons: list[str] = Field(default_factory=list)
    assessments: list[RiskAssessment] = Field(min_length=3, max_length=3)
    model_versions: dict[str, str]
    signoff_required: Literal[True] = True
    synthetic: Literal[True] = True
