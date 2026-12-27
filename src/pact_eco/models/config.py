"""Run, resource, repair, and upgrade configuration schemas."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from pact_eco.models.action import ActionType
from pact_eco.models.base import PactModel, SchemaModel
from pact_eco.models.risk import RiskGatePolicy


class RunSection(PactModel):
    seed: int = 20261224
    adapter: str = "mock"
    execution_backend: Literal["local_mock", "local_direct", "mock_isf", "isf"] = "local_mock"
    artifact_store: Literal["local", "isf"] = "local"
    orchestration_api_version: str = "1.0"
    max_trials: int = Field(default=6, ge=1)
    parallel_slots: int = Field(default=3, ge=1)
    stopping_mode: Literal["off", "shadow", "enforce"] = "shadow"
    output_dir: str = "runs"

    @model_validator(mode="after")
    def local_defaults(self) -> "RunSection":
        if self.execution_backend in {"local_mock", "mock_isf"} and self.adapter != "mock":
            raise ValueError("Mock execution backends require adapter=mock")
        if self.execution_backend == "isf" and self.artifact_store != "isf":
            raise ValueError("ISF execution requires artifact_store=isf")
        return self


class PlannerSection(PactModel):
    initial_templates: list[str] = Field(
        default_factory=lambda: ["default", "robust", "physical_safe"]
    )
    enable_dynamic_supplement: bool = True
    max_new_trials_per_round: int = Field(default=2, ge=0)
    clock_skew_abstain_threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    near_critical_margin_ps: float = Field(default=20.0, ge=0.0)
    lookahead_margin_ps: float = Field(default=100.0, ge=0.0)
    interaction_penalty_ratio: float = Field(default=0.25, gt=0.0, le=1.0)
    power_risk_weight: float = Field(default=0.8, ge=0.0)
    area_risk_weight: float = Field(default=0.4, ge=0.0)
    physical_risk_weight: float = Field(default=20.0, ge=0.0)
    uncertainty_risk_weight: float = Field(default=0.5, ge=0.0)


class RescueSection(PactModel):
    enabled: bool = True
    max_flows_per_trial: int = Field(default=1, ge=0, le=1)
    allowed_actions: list[ActionType] = Field(
        default_factory=lambda: [ActionType.VT_SWAP, ActionType.SIZING]
    )
    reserve_area_pct: float = Field(default=0.5, ge=0.0)
    reserve_power_pct: float = Field(default=0.5, ge=0.0)
    max_cpu_hours: float = Field(default=0.01, ge=0.0, allow_inf_nan=False)
    max_wall_minutes: float = Field(default=0.1, ge=0.0, allow_inf_nan=False)
    max_disk_gb: float = Field(default=0.005, ge=0.0, allow_inf_nan=False)


class ModelSection(PactModel):
    residual_quantile: float = Field(default=0.95, ge=0.0, le=1.0)
    min_neighbor_confidence: float = Field(default=0.25, ge=0.0, le=1.0)
    early_stop_probability: float = Field(default=0.99, ge=0.0, le=1.0)


class ResourcePolicy(PactModel):
    profile: Literal["mock", "plan_only", "minimal", "balanced", "closure_max", "custom"]
    max_run_disk_gb: float = Field(gt=0.0, allow_inf_nan=False)
    max_total_cpu_hours: float = Field(gt=0.0, allow_inf_nan=False)
    max_wall_minutes: float = Field(gt=0.0, allow_inf_nan=False)
    max_ram_gb: float = Field(gt=0.0, allow_inf_nan=False)
    max_parallel_trials: int = Field(ge=1)
    max_dmsa_workers: int = Field(ge=0)
    max_implementation_jobs: int = Field(ge=0)
    max_signoff_jobs: int = Field(ge=0)
    max_extraction_jobs: int = Field(default=0, ge=0)
    max_machine_count: int = Field(default=1, ge=1)
    max_cpu_cores: int = Field(default=1, ge=1)
    license_tokens: dict[str, int]
    on_exhausted: Literal[
        "STOP_NEW_AND_FINISH_CURRENT",
        "STOP_ALL_AND_KEEP_INCUMBENT",
        "PAUSE_FOR_USER",
        "PLAN_ONLY_FALLBACK",
    ] = "STOP_NEW_AND_FINISH_CURRENT"
    retention_days: int = Field(default=7, ge=0)
    history_db_max_gb: float = Field(default=0.5, gt=0.0, allow_inf_nan=False)
    preserve_on_cleanup: list[str] = Field(
        default_factory=lambda: ["baseline", "incumbent", "verdict", "audit_logs"]
    )

    @model_validator(mode="after")
    def validate_policy(self) -> "ResourcePolicy":
        if any(value < 0 for value in self.license_tokens.values()):
            raise ValueError("license token limits must be non-negative")
        required = {"baseline", "incumbent", "verdict", "audit_logs"}
        if not required.issubset(self.preserve_on_cleanup):
            raise ValueError("baseline, incumbent, verdict, and audit_logs must be protected")
        if self.profile == "plan_only" and (
            self.max_implementation_jobs or self.max_signoff_jobs or self.max_extraction_jobs
        ):
            raise ValueError("plan_only cannot allocate implementation/signoff jobs")
        if self.profile == "minimal" and self.max_parallel_trials != 1:
            raise ValueError("minimal profile requires max_parallel_trials=1")
        if self.profile == "mock" and any(
            key != "mock" for key in self.license_tokens
        ):
            raise ValueError("mock profile permits only the synthetic mock license")
        return self


class RepairPolicy(PactModel):
    allowed_methods: list[ActionType] = Field(
        default_factory=lambda: [
            ActionType.VT_SWAP,
            ActionType.SIZING,
            ActionType.BUFFER_INSERTION,
            ActionType.DELAY_INSERTION,
            ActionType.SLOW_CELL,
        ]
    )
    excluded_regions: list[str] = Field(default_factory=list)
    max_buffer_actions: int = Field(default=8, ge=0)
    max_displacement_um: float = Field(default=20.0, ge=0.0)
    max_setup_hold_margin_ps: float = Field(default=500.0, gt=0.0)

    @model_validator(mode="after")
    def mvp_actions_only(self) -> "RepairPolicy":
        forbidden = {
            ActionType.BUFFER_REMOVAL,
            ActionType.CLOCK_ECO,
            ActionType.COMPLEX_SI_ECO,
        }
        if forbidden.intersection(self.allowed_methods):
            raise ValueError("repair whitelist contains an action outside the MVP")
        if not self.allowed_methods:
            raise ValueError("allowed_methods cannot be empty")
        return self


class UXSection(PactModel):
    progress_verbosity: Literal["quiet", "summary", "detailed", "debug"] = "summary"
    require_approval_for: list[str] = Field(
        default_factory=lambda: ["enforce_stopping", "hard_contract_change", "global_override"]
    )
    support_bundle_max_mb: int = Field(default=100, ge=1)
    support_bundle_include_raw_db: bool = False


class UpgradeSection(PactModel):
    active_policy_pack: str = "builtin-v1"
    apply_to: Literal["new_trials_only"] = "new_trials_only"
    canary_trials: int = Field(default=1, ge=0)
    allow_network: bool = False


class HistorySection(PactModel):
    enabled: bool = False
    backend: Literal["jsonl", "sqlite"] = "jsonl"
    store_path: str = "runs/history/residuals.jsonl"
    override_dir: str = "runs/overrides"
    auto_record: bool = True
    min_samples: int = Field(default=3, ge=1)
    similarity_tau: float = Field(default=0.25, gt=0.0, allow_inf_nan=False)
    max_age_days: int = Field(default=3650, ge=1)
    current_tool_version: str = "1.0.0"


class RunConfig(SchemaModel):
    run: RunSection = RunSection()
    planner: PlannerSection = PlannerSection()
    rescue: RescueSection = RescueSection()
    models: ModelSection = ModelSection()
    risk: RiskGatePolicy = RiskGatePolicy()
    history: HistorySection = HistorySection()
    resources: ResourcePolicy
    repair: RepairPolicy = RepairPolicy()
    ux: UXSection = UXSection()
    upgrades: UpgradeSection = UpgradeSection()

    @model_validator(mode="after")
    def validate_run(self) -> "RunConfig":
        if self.run.parallel_slots > self.resources.max_parallel_trials:
            raise ValueError("run.parallel_slots exceeds resources.max_parallel_trials")
        if self.planner.lookahead_margin_ps < self.planner.near_critical_margin_ps:
            raise ValueError("lookahead margin must be >= near-critical margin")
        if self.resources.profile == "mock" and self.run.adapter != "mock":
            raise ValueError("mock resource profile requires adapter=mock")
        return self
