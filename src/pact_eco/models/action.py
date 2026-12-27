"""Action templates, planned actions, and exported change sets."""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import Field, model_validator

from pact_eco.models.base import PactModel, SchemaModel


class ActionType(str, Enum):
    VT_SWAP = "vt_swap"
    SIZING = "sizing"
    BUFFER_INSERTION = "buffer_insertion"
    DELAY_INSERTION = "delay_insertion"
    SLOW_CELL = "slow_cell"
    INVERTER_PAIR_INSERTION = "inverter_pair_insertion"
    BUFFER_REMOVAL = "buffer_removal"
    CLOCK_ECO = "clock_eco"
    COMPLEX_SI_ECO = "complex_si_eco"


class ExecutionStatus(str, Enum):
    PENDING = "pending"
    FULLY_APPLIED = "fully_applied"
    APPLIED_WITH_SUBSTITUTION = "applied_with_substitution"
    APPLIED_WITH_DISPLACEMENT = "applied_with_displacement"
    PARTIALLY_APPLIED = "partially_applied"
    FAILED = "failed"


class PredictionInterval(PactModel):
    lower_ps: float
    upper_ps: float

    @model_validator(mode="after")
    def ordered(self) -> "PredictionInterval":
        if self.lower_ps > self.upper_ps:
            raise ValueError("prediction interval lower bound exceeds upper bound")
        return self


class ActionCosts(PactModel):
    area_increase_pct: float = Field(default=0.0, ge=0.0)
    leakage_power_increase_pct: float = Field(default=0.0, ge=0.0)
    dynamic_power_increase_pct: float = Field(default=0.0, ge=0.0)
    total_power_increase_pct: float = Field(default=0.0, ge=0.0)
    new_nets: int = Field(default=0, ge=0)
    displacement_um: float = Field(default=0.0, ge=0.0)
    reroute_estimate_um: float = Field(default=0.0, ge=0.0)
    buffer_count: int = Field(default=0, ge=0)


class ActionTemplate(SchemaModel):
    template_id: str
    template_version: str
    action_type: ActionType
    risk_class: Literal["A", "B", "C", "D", "E", "F"]
    old_new_cell_compatible: bool = True
    same_footprint: bool
    same_pin_geometry: bool
    default_effects: dict[str, float]
    scenario_effects: dict[str, dict[str, float]] = Field(default_factory=dict)
    costs: ActionCosts = ActionCosts()
    implementation_failure_prior: float = Field(ge=0.0, le=1.0)
    physical_risk: float = Field(ge=0.0, le=1.0)
    prediction_uncertainty_ps: float = Field(ge=0.0)
    allowed_rescue_usage: bool = False

    @model_validator(mode="after")
    def validate_effects(self) -> "ActionTemplate":
        if set(self.default_effects) - {"setup", "hold"}:
            raise ValueError("template effects may only contain setup and hold")
        for effects in self.scenario_effects.values():
            if set(effects) - {"setup", "hold"}:
                raise ValueError("scenario effects may only contain setup and hold")
        if self.risk_class == "F" or self.action_type in {
            ActionType.CLOCK_ECO,
            ActionType.COMPLEX_SI_ECO,
        }:
            raise ValueError("complex clock/SI actions are outside the MVP")
        return self

    def effects_for(self, scenario: str) -> dict[str, float]:
        return {**self.default_effects, **self.scenario_effects.get(scenario, {})}


class ECOAction(SchemaModel):
    action_id: str
    plan_id: str
    action_type: ActionType
    target_check: Literal["setup", "hold"]
    target_group: str
    target_endpoints: list[str]
    region: str
    template_id: str
    template_version: str
    predicted_effects: dict[str, dict[str, float]]
    predicted_costs: ActionCosts = ActionCosts()
    physical_risk: float = Field(ge=0.0, le=1.0)
    uncertainty_ps: float = Field(ge=0.0)
    implementation_failure_prior: float = Field(ge=0.0, le=1.0)
    prediction_interval: PredictionInterval
    execution_status: ExecutionStatus = ExecutionStatus.PENDING
    actual_execution_fields: dict[str, Any] = Field(default_factory=dict)
    score: float = 0.0
    selection_reason: str = ""
    synthetic: Literal[True] = True


class ChangeSet(SchemaModel):
    change_set_id: str
    plan_id: str
    fidelity: Literal["L2"] = "L2"
    actions: list[ECOAction]
    content_hash: str
    synthetic: Literal[True] = True
