"""M5 warm-start summaries and design-local calibration records."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from pact_eco.models.base import PactModel, SchemaModel


class WarmStartSummary(PactModel):
    enabled: bool = True
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    neighbor_count: int = Field(default=0, ge=0)
    source: Literal["global_default", "global", "neighbor", "current_design"] = "global_default"
    fingerprint: str = ""
    default_trial_required: bool = True
    recommended_template: str = "default"
    calibration_ids: list[str] = Field(default_factory=list)
    override_ids: list[str] = Field(default_factory=list)
    synthetic: Literal[True] = True


class DesignCalibration(SchemaModel):
    calibration_id: str
    design_id: str
    source_override_id: str
    action_types: list[str] = Field(default_factory=list)
    setup_optimism_bias_ps: float = 0.0
    additional_guardband_ps: float = Field(default=0.0, ge=0.0)
    increase_uncertainty_pct: float = Field(default=0.0, ge=0.0)
    created_at: datetime
    synthetic: Literal[True] = True


class OverrideAuditRecord(SchemaModel):
    audit_id: str
    override_id: str
    event: Literal["validated", "dry_run", "applied", "revoked", "calibration_committed"]
    actor: str
    occurred_at: datetime
    details: dict[str, str | int | float | bool | list[str]] = Field(default_factory=dict)
    synthetic: Literal[True] = True
