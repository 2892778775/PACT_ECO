"""Versioned engineer override and policy-pack schemas."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Literal

from pydantic import Field, model_validator

from pact_eco.models.base import PactModel, SchemaModel

_SCOPE_ORDER = ["action", "plan", "trial", "region", "scenario", "design", "project", "global"]


class OverrideScope(PactModel):
    type: Literal["action", "plan", "trial", "region", "scenario", "design", "project", "global"]
    design_id: str | None = None
    project_id: str | None = None
    region_id: str | None = None
    scenario_ids: list[str] = Field(default_factory=list)
    action_ids: list[str] = Field(default_factory=list)
    plan_id: str | None = None
    trial_id: str | None = None

    @model_validator(mode="after")
    def validate_scope(self) -> "OverrideScope":
        required_field = {
            "action": "action_ids",
            "plan": "plan_id",
            "trial": "trial_id",
            "region": "region_id",
            "scenario": "scenario_ids",
            "design": "design_id",
            "project": "project_id",
        }.get(self.type)
        if required_field and not getattr(self, required_field):
            raise ValueError(f"{self.type} scope requires {required_field}")
        if self.type == "global" and any(
            [self.design_id, self.project_id, self.region_id, self.plan_id, self.trial_id]
        ):
            raise ValueError("global scope cannot contain narrower identifiers")
        return self


class OverrideEffect(PactModel):
    type: Literal["residual_bias", "action_mask", "decision", "model_pin"]
    action_types: list[str] = Field(default_factory=list)
    setup_optimism_bias_ps: float = 0.0
    additional_guardband_ps: float = Field(default=0.0, ge=0.0)
    increase_uncertainty_pct: float = Field(default=0.0, ge=0.0)


class OverrideApplication(PactModel):
    mode: Literal[
        "new_candidates_only", "new_candidates_and_recheck_active_plan", "new_trials_only"
    ]
    require_l2_recheck: bool = True
    expires_at: datetime
    max_uses: int = Field(ge=1)


class OverrideApproval(PactModel):
    status: Literal["pending", "approved", "rejected"]
    approver: str | None = None

    @model_validator(mode="after")
    def approver_required(self) -> "OverrideApproval":
        if self.status == "approved" and not self.approver:
            raise ValueError("approved override requires an approver")
        return self


class OverrideRollback(PactModel):
    previous_override_id: str | None = None


class EngineerOverride(SchemaModel):
    override_id: str
    author: str
    priority: int = 0
    reason: str = Field(min_length=8)
    evidence: list[str] = Field(min_length=1)
    scope: OverrideScope
    effect: OverrideEffect
    application: OverrideApplication
    approval: OverrideApproval
    rollback: OverrideRollback = OverrideRollback()
    use_count: int = Field(default=0, ge=0)
    revoked: bool = False

    @model_validator(mode="after")
    def validate_override(self) -> "EngineerOverride":
        if self.scope.type == "global" and self.approval.status != "approved":
            raise ValueError("global override requires explicit approval")
        if self.use_count > self.application.max_uses:
            raise ValueError("override use_count exceeds max_uses")
        if self.application.mode == "new_candidates_and_recheck_active_plan" and not self.application.require_l2_recheck:
            raise ValueError("active plan changes require L2 recheck")
        return self


class PolicyCompatibility(PactModel):
    contract_schema: str
    requires_capabilities: list[str] = Field(default_factory=list)


class PolicyRollout(PactModel):
    mode: Literal["shadow", "canary", "promote"]
    apply_to: Literal["new_trials_only"] = "new_trials_only"
    canary_trials: int = Field(default=1, ge=0)


class PolicyPack(SchemaModel):
    pack_id: str
    pack_version: str
    min_platform_version: str
    checksum: str
    parent_version: str | None = None
    contents: dict[str, str]
    compatibility: PolicyCompatibility
    rollout: PolicyRollout
    rollback_to: str | None = None

    @model_validator(mode="after")
    def validate_pack(self) -> "PolicyPack":
        if not re.fullmatch(r"[0-9a-f]{64}", self.checksum):
            raise ValueError("policy pack checksum must be a SHA-256 hex digest")
        if not re.fullmatch(r"\d+\.\d+\.\d+", self.pack_version):
            raise ValueError("pack_version must use semantic major.minor.patch")
        if not re.fullmatch(r"\d+\.\d+\.\d+", self.min_platform_version):
            raise ValueError("min_platform_version must use semantic major.minor.patch")
        if self.rollout.mode == "canary" and self.rollout.canary_trials == 0:
            raise ValueError("canary rollout requires at least one trial")
        if not self.contents:
            raise ValueError("policy pack contents cannot be empty")
        return self
