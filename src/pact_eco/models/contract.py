"""Versioned clean/acceptance contract."""

from __future__ import annotations

from pydantic import Field, model_validator

from pact_eco.models.base import PactModel, SchemaModel
from pact_eco.utils.ids import stable_digest


class Units(PactModel):
    time: str = "ps"
    area: str = "um2"
    power: str = "mW"
    length: str = "um"


class TimingConstraint(PactModel):
    margin_ps: float = 0.0
    tns_target_ps: float = Field(default=0.0, le=0.0)
    nvp_target: int = Field(default=0, ge=0)


class HardConstraints(PactModel):
    setup: TimingConstraint = TimingConstraint()
    hold: TimingConstraint = TimingConstraint()
    new_drc_violations_max: int = Field(default=0, ge=0)
    area_increase_pct_max: float = Field(default=5.0, ge=0.0)
    total_power_increase_pct_max: float = Field(default=5.0, ge=0.0)
    leakage_power_increase_pct_max: float = Field(default=10.0, ge=0.0)
    unresolved_eco_actions_max: int = Field(default=0, ge=0)
    final_signoff_required: bool = True


class SelectionPolicy(PactModel):
    ordered_objectives: list[str] = Field(
        default_factory=lambda: [
            "hard_constraints_satisfied",
            "higher_min_setup_margin",
            "higher_min_hold_margin",
            "lower_total_power_increase",
            "lower_area_increase",
            "lower_physical_disruption",
            "lower_eco_flow_count",
        ]
    )


class ContractScope(PactModel):
    timing_checks: list[str] = Field(default_factory=lambda: ["setup", "hold"])
    drc_checks: list[str] = Field(
        default_factory=lambda: ["max_transition", "max_capacitance", "max_fanout"]
    )
    scenarios: str | list[str] = "all_active"


class AcceptancePolicy(PactModel):
    early_accept_by_model_allowed: bool = False

    @model_validator(mode="after")
    def reject_model_acceptance(self) -> "AcceptancePolicy":
        if self.early_accept_by_model_allowed:
            raise ValueError("early model acceptance violates the signoff contract")
        return self


class QoRContract(SchemaModel):
    schema_version: str = "2.0"
    contract_id: str
    units: Units = Units()
    scope: ContractScope = ContractScope()
    hard_constraints: HardConstraints = HardConstraints()
    selection_policy: SelectionPolicy = SelectionPolicy()
    acceptance: AcceptancePolicy = AcceptancePolicy()

    @model_validator(mode="after")
    def validate_scope(self) -> "QoRContract":
        if set(self.scope.timing_checks) - {"setup", "hold"}:
            raise ValueError("MVP timing_checks may only contain setup and hold")
        allowed_drc = {"max_transition", "max_capacitance", "max_fanout"}
        if set(self.scope.drc_checks) - allowed_drc:
            raise ValueError("unsupported DRC check in QoRContract")
        if not self.scope.timing_checks:
            raise ValueError("at least one timing check is required")
        return self

    @property
    def content_hash(self) -> str:
        return stable_digest(self.model_dump(mode="json"))
