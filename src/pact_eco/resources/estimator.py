"""Deterministic M3 preflight resource estimation and hard-budget validation."""

from __future__ import annotations

from math import ceil

from pydantic import Field

from pact_eco.errors import ResourceError, diagnostic
from pact_eco.models.base import SchemaModel
from pact_eco.models.config import ResourcePolicy, RunConfig

DEGRADATION_ORDER = [
    "Stop starting new trials and finish current trials",
    "Reduce parallel_slots",
    "Defer optional candidate search or history training",
    "Switch to plan_only before implementation resources are acquired",
    "Pause and request a user decision",
]


class ResourceEstimate(SchemaModel):
    expected_trials: int = Field(ge=0)
    peak_parallel_trials: int = Field(ge=0)
    peak_dmsa_workers: int = Field(ge=0)
    peak_implementation_jobs: int = Field(ge=0)
    peak_extraction_jobs: int = Field(default=0, ge=0)
    peak_signoff_jobs: int = Field(ge=0)
    peak_machine_count: int = Field(default=0, ge=0)
    peak_cpu_cores: int = Field(default=0, ge=0)
    peak_license_tokens: dict[str, int] = Field(default_factory=dict)
    estimated_cpu_hours: float = Field(ge=0.0, allow_inf_nan=False)
    estimated_wall_minutes: float = Field(ge=0.0, allow_inf_nan=False)
    estimated_ram_gb: float = Field(ge=0.0, allow_inf_nan=False)
    estimated_disk_gb: float = Field(ge=0.0, allow_inf_nan=False)
    estimated_queue_minutes: float = Field(default=0.0, ge=0.0)
    baseline_disk_gb: float = Field(default=0.0, ge=0.0)
    per_trial_disk_gb: float = Field(default=0.0, ge=0.0)
    rescue_disk_gb: float = Field(default=0.0, ge=0.0)
    rescue_cpu_hours: float = Field(default=0.0, ge=0.0)
    degradation_options: list[str] = Field(default_factory=list)
    synthetic: bool = True


class ResourceEstimator:
    """Synthetic cost model. Real adapters must replace costs from discovered capabilities."""

    CPU_HOURS_PER_TRIAL = 0.05
    WALL_MINUTES_PER_TRIAL = 0.5
    RAM_GB_PER_TRIAL = 0.25
    BASELINE_DISK_GB = 0.02
    DISK_GB_PER_TRIAL = 0.01
    RESCUE_DISK_GB_PER_TRIAL = 0.005
    RESCUE_CPU_HOURS_PER_TRIAL = 0.01

    def __init__(self, config: RunConfig) -> None:
        self.config = config

    def estimate(self, template_names: list[str], *, parallel: bool = False) -> ResourceEstimate:
        trials = len(template_names)
        slots = self.config.run.parallel_slots if parallel else 1
        peak = min(trials, slots, self.config.resources.max_parallel_trials) if trials else 0
        plan_only = self.config.resources.profile == "plan_only"
        rescue = self.config.rescue.enabled and self.config.rescue.max_flows_per_trial > 0 and not plan_only
        return ResourceEstimate(
            expected_trials=trials,
            peak_parallel_trials=peak,
            peak_dmsa_workers=1 if trials else 0,
            peak_implementation_jobs=0 if plan_only else peak,
            peak_extraction_jobs=0 if plan_only else peak,
            peak_signoff_jobs=0 if plan_only else peak,
            peak_machine_count=0 if plan_only or not trials else 1,
            peak_cpu_cores=0 if plan_only or not trials else 1,
            peak_license_tokens={"mock": 0 if plan_only or not trials else 1},
            estimated_cpu_hours=trials * self.CPU_HOURS_PER_TRIAL,
            estimated_wall_minutes=(ceil(trials / peak) * self.WALL_MINUTES_PER_TRIAL) if peak else 0.0,
            estimated_ram_gb=peak * self.RAM_GB_PER_TRIAL,
            estimated_disk_gb=self.BASELINE_DISK_GB + trials * self.DISK_GB_PER_TRIAL,
            baseline_disk_gb=self.BASELINE_DISK_GB,
            per_trial_disk_gb=self.DISK_GB_PER_TRIAL,
            rescue_disk_gb=trials * self.config.rescue.max_disk_gb if rescue else 0.0,
            rescue_cpu_hours=trials * self.config.rescue.max_cpu_hours if rescue else 0.0,
            degradation_options=list(DEGRADATION_ORDER),
            synthetic=True,
        )

    def validate(self, estimate: ResourceEstimate) -> None:
        policy = self.config.resources
        failures = self._failures(estimate, policy)
        if not failures:
            return
        raise ResourceError(
            diagnostic(
                "PACT-RESOURCE-003",
                "Preflight resource estimate exceeds a user hard budget; run was not started.",
                evidence={
                    "failures": failures,
                    "estimate": estimate.model_dump(mode="json"),
                    "contract_changed": False,
                },
                recommended_actions=list(DEGRADATION_ORDER),
                impact={"run_started": False, "implementation_started": False},
                can_resume=False,
                owner="user",
            )
        )

    def validate_total(self, template_names: list[str], *, parallel: bool = False) -> ResourceEstimate:
        estimate = self.estimate(template_names, parallel=parallel)
        self.validate(estimate)
        return estimate

    def _failures(self, estimate: ResourceEstimate, policy: ResourcePolicy) -> list[str]:
        failures = []
        comparisons = [
            (estimate.estimated_cpu_hours + estimate.rescue_cpu_hours, policy.max_total_cpu_hours, "CPU hours"),
            (estimate.estimated_wall_minutes + estimate.estimated_queue_minutes, policy.max_wall_minutes, "wall minutes"),
            (estimate.estimated_ram_gb, policy.max_ram_gb, "RAM GB"),
            (estimate.estimated_disk_gb + estimate.rescue_disk_gb, policy.max_run_disk_gb, "disk GB"),
            (estimate.peak_parallel_trials, policy.max_parallel_trials, "parallel trials"),
            (estimate.peak_dmsa_workers, policy.max_dmsa_workers, "DMSA workers"),
            (estimate.peak_machine_count, policy.max_machine_count, "machines"),
            (estimate.peak_cpu_cores, policy.max_cpu_cores, "CPU cores"),
        ]
        # Zero external job limits are valid for synthetic Mock execution; no real job is allocated.
        if self.config.run.adapter != "mock" and policy.profile != "plan_only" and estimate.peak_machine_count:
            comparisons.extend([
                (estimate.peak_implementation_jobs, policy.max_implementation_jobs, "implementation jobs"),
                (estimate.peak_extraction_jobs, policy.max_extraction_jobs, "extraction jobs"),
                (estimate.peak_signoff_jobs, policy.max_signoff_jobs, "signoff jobs"),
            ])
        if policy.on_exhausted != "PLAN_ONLY_FALLBACK":
            for resource_name, actual in estimate.peak_license_tokens.items():
                limit = policy.license_tokens.get(resource_name, 0)
                if actual > limit:
                    failures.append(f"license {resource_name}: estimated {actual} exceeds hard limit {limit}")
        for actual, limit, name in comparisons:
            if actual > limit:
                failures.append(f"{name}: estimated {actual} exceeds hard limit {limit}")
        return failures
