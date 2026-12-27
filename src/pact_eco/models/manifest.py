"""Synthetic design input and handoff schemas."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from pact_eco.models.base import PactModel, SchemaModel
from pact_eco.models.contract import Units
from pact_eco.models.risk import RiskGateFeatures


class ScenarioSpec(PactModel):
    scenario_id: str
    mode: str
    corner: str
    active: bool = True
    si_enabled: bool = True
    variation_enabled: bool = True
    pba_enabled: bool = True


class ScenarioSlacks(PactModel):
    setup: float
    hold: float


class RootCause(PactModel):
    cell_delay: float = Field(ge=0.0, le=1.0)
    net_delay: float = Field(ge=0.0, le=1.0)
    input_slew: float = Field(ge=0.0, le=1.0)
    clock_skew: float = Field(ge=0.0, le=1.0)
    si_delta: float = Field(ge=0.0, le=1.0)

    @property
    def dominant(self) -> str:
        return max(self.model_dump(), key=self.model_dump().get)


class PhysicalContext(PactModel):
    congestion: float = Field(ge=0.0, le=1.0)
    available_site: float = Field(ge=0.0, le=1.0)
    displacement_risk: float = Field(ge=0.0, le=1.0)


class Endpoint(PactModel):
    endpoint_id: str
    shared_group: str
    region: str = "default"
    scenario_slacks: dict[str, ScenarioSlacks]
    root_cause: RootCause
    physical: PhysicalContext


class DMSACapabilities(PactModel):
    fix_eco_timing: bool = True
    fix_eco_drc_types: list[str] = Field(
        default_factory=lambda: ["max_transition", "max_capacitance", "max_fanout"]
    )
    fix_eco_power: bool = True
    setup_hold_margin: bool = True
    power_aware_options: list[str] = Field(default_factory=lambda: ["leakage", "total"])
    physical_modes: list[str] = Field(default_factory=lambda: ["congestion_aware"])
    pba_modes: list[str] = Field(default_factory=lambda: ["path"])
    si_support: bool = True
    clock_eco_support: bool = False
    load_cell_support: bool = True
    licenses: list[str] = Field(default_factory=lambda: ["mock"])


class BaselineQoR(PactModel):
    baseline_id: str
    synthetic: Literal[True] = True
    area_um2: float = Field(gt=0.0)
    total_power_mw: float = Field(gt=0.0)
    leakage_power_mw: float = Field(ge=0.0)
    drc_violations: dict[str, int] = Field(default_factory=dict)


class HealthReport(PactModel):
    healthy: bool
    issues: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    synthetic: bool = True


class DesignManifest(SchemaModel):
    design_id: str
    project_family: str = "default"
    synthetic: Literal[True] = True
    units: Units = Units()
    scenarios: list[ScenarioSpec]
    baseline: BaselineQoR
    endpoints: list[Endpoint]
    capabilities: DMSACapabilities = DMSACapabilities()
    excluded_regions: list[str] = Field(default_factory=list)
    clock_skew_abstain_threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    risk_features: RiskGateFeatures | None = None

    @model_validator(mode="after")
    def validate_design(self) -> "DesignManifest":
        scenario_ids = [scenario.scenario_id for scenario in self.scenarios]
        if len(scenario_ids) != len(set(scenario_ids)):
            raise ValueError("scenario_id values must be unique")
        active = {scenario.scenario_id for scenario in self.scenarios if scenario.active}
        if not active:
            raise ValueError("at least one active scenario is required")
        endpoint_ids = [endpoint.endpoint_id for endpoint in self.endpoints]
        if len(endpoint_ids) != len(set(endpoint_ids)):
            raise ValueError("endpoint_id values must be unique")
        for endpoint in self.endpoints:
            if set(endpoint.scenario_slacks) != active:
                raise ValueError(
                    f"{endpoint.endpoint_id} must provide exactly all active scenario slacks"
                )
        return self

    @property
    def active_scenarios(self) -> list[str]:
        return [scenario.scenario_id for scenario in self.scenarios if scenario.active]


class HandoffTestBaseline(PactModel):
    golden_passed: list[str] = Field(default_factory=list)
    pytest_command: str = "python -m pytest"


class MockRunReproduction(PactModel):
    manifest: str = "fixtures/design_basic.yaml"
    config: str = "configs/default_run.yaml"
    seed: int = 20261224


class HandoffManifest(PactModel):
    handoff_version: str = "1.0"
    spec_version: str = "2.2"
    code_commit_or_hash: str = "TO_POPULATE"
    adapter_api_version: str = "1.0"
    python_version: str = "3.11+"
    dependency_lock_hash: str = "TO_POPULATE"
    test_baseline: HandoffTestBaseline = HandoffTestBaseline()
    mock_run_reproduction: MockRunReproduction = MockRunReproduction()
    pending_company_mappings: list[str] = Field(default_factory=list)
    sensitive_data_included: Literal[False] = False
