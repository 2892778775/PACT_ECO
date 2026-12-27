"""M2-M6 execution, residual, stopping, QoR, and resource-deviation metrics."""

from __future__ import annotations

from pydantic import Field

from pact_eco.metrics.timing import action_residuals, residual_summary
from pact_eco.models.base import SchemaModel
from pact_eco.models.trial import RunSummary, TrialStatus
from pact_eco.utils.weighted_stats import weighted_quantile


class RunMetrics(SchemaModel):
    run_id: str
    closure_at_1: bool
    overall_closure_at_1: bool
    eligible_coverage: float = Field(default=0.0, ge=0.0, le=1.0)
    abstain_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    trials_to_closure: int | None = Field(default=None, ge=0)
    rollback_rate: float = Field(ge=0.0, le=1.0)
    residual_wns_ps: float = Field(default=0.0)
    residual_tns_ps: float = Field(default=0.0)
    residual_nvp: int = Field(default=0, ge=0)
    residual_mae_ps: float = Field(default=0.0, ge=0.0)
    residual_p90_ps: float = Field(default=0.0, ge=0.0)
    residual_p95_ps: float = Field(default=0.0, ge=0.0)
    residual_sample_count: int = Field(default=0, ge=0)
    interval_coverage: float | None = Field(default=None, ge=0.0, le=1.0)
    interval_sample_count: int = Field(default=0, ge=0)
    false_termination_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    false_termination_evaluable_count: int = Field(default=0, ge=0)
    wrong_continue_cost_cpu_hours: float = Field(default=0.0, ge=0.0)
    cpu_hours: float = Field(default=0.0, ge=0.0)
    wall_minutes: float = Field(default=0.0, ge=0.0)
    saved_compute_cpu_hours: float = Field(default=0.0, ge=0.0)
    area_increase_pct: float = Field(default=0.0, ge=0.0)
    total_power_increase_pct: float = Field(default=0.0, ge=0.0)
    buffer_count: int = Field(default=0, ge=0)
    displacement_um: float = Field(default=0.0, ge=0.0)
    eco_flow_count: int = Field(default=0, ge=0)
    peak_mock_jobs: int = Field(default=0, ge=0)
    peak_disk_gb: float = Field(default=0.0, ge=0.0)
    peak_cpu_cores: int = Field(default=0, ge=0)
    peak_ram_gb: float = Field(default=0.0, ge=0.0)
    peak_dmsa_workers: int = Field(default=0, ge=0)
    peak_license_tokens: dict[str, int] = Field(default_factory=dict)
    peak_machine_count: int = Field(default=0, ge=0)
    queue_minutes: float = Field(default=0.0, ge=0.0)
    expired_lease_count: int = Field(default=0, ge=0)
    reclaimed_disk_gb: float = Field(default=0.0, ge=0.0)
    resource_estimate_error: dict[str, float] = Field(default_factory=dict)
    resource_estimate_absolute_error: dict[str, float] = Field(default_factory=dict)
    override_lead_time_minutes: float | None = Field(default=None, ge=0.0)
    upgrade_rollback_time_minutes: float | None = Field(default=None, ge=0.0)
    diagnostic_recovery_success: bool | None = None
    support_bundle_size_bytes: int = Field(default=0, ge=0)
    redaction_failure_count: int = Field(default=0, ge=0)
    orphan_job_count: int = Field(default=0, ge=0)
    real_license_count: int = Field(default=0, ge=0)
    synthetic: bool = True

    def normalized(self) -> dict:
        data = self.model_dump(mode="json", exclude={
            "run_id", "peak_disk_gb", "resource_estimate_error", "resource_estimate_absolute_error"
        })
        # Serialized artifact sizes may differ slightly by backend; business metrics remain comparable.
        data["resource_estimate_error"] = {
            key: value for key, value in self.resource_estimate_error.items() if key != "disk_gb"
        }
        data["resource_estimate_absolute_error"] = {
            key: value for key, value in self.resource_estimate_absolute_error.items() if key != "disk_gb"
        }
        return data


def _estimate_error(actual: float, estimated: float) -> float:
    if estimated == 0.0:
        return 0.0 if actual == 0.0 else 1.0
    return (actual - estimated) / estimated


def _cpu_hours(execution) -> float:
    if execution.receipt is None:
        return 0.0
    usage = execution.receipt.actual_usage
    return usage.get("cpu_hours", usage.get("stages_completed", 0.0) * 0.01)


def build_run_metrics(summary: RunSummary, executions: list) -> RunMetrics:
    ordered = list(executions)
    accepted_index = next((
        index for index, execution in enumerate(ordered)
        if execution.record.status == TrialStatus.ACCEPTED
    ), None)
    accepted = accepted_index is not None
    accepted_execution = ordered[accepted_index] if accepted else None
    eligible = [execution for execution in ordered if not execution.plan.abstained]
    covered = [
        execution for execution in eligible
        if execution.record.status not in {TrialStatus.ABSTAINED, TrialStatus.FAILED}
    ]
    residuals = []
    absolute_residuals = []
    interval_hits = 0
    interval_count = 0
    for execution in ordered:
        if execution.signoff is None or execution.plan.combined_l2 is None:
            continue
        values = action_residuals(execution.plan.combined_l2, execution.signoff)
        residuals.append(residual_summary(values))
        absolute_residuals.extend(
            abs(value)
            for scenarios in values.values()
            for checks in scenarios.values()
            for value in checks.values()
        )
        for action in execution.plan.actions:
            for endpoint_id in action.target_endpoints:
                for scenario, checks in values.get(endpoint_id, {}).items():
                    for residual in checks.values():
                        interval_count += 1
                        if abs(residual) <= action.uncertainty_ps:
                            interval_hits += 1
    weighted_count = sum(item["sample_count"] for item in residuals)
    mae_numerator = sum(
        (item["setup_mae_ps"] + item["hold_mae_ps"]) * item["sample_count"] / 2.0
        for item in residuals
    )
    rollbacks = sum(execution.record.rollback_complete for execution in ordered)
    wrong_continue = sum(
        _cpu_hours(execution)
        for execution in ordered
        if execution.record.status == TrialStatus.REJECTED
        and any(decision.decision == "continue" and not decision.shadow_only
                for decision in execution.record.decision_history)
    )
    side_effects = accepted_execution.signoff.side_effects if accepted_execution and accepted_execution.signoff else None
    timing = accepted_execution.signoff.timing if accepted_execution and accepted_execution.signoff else {}
    estimate_error = {
        "cpu_hours": _estimate_error(summary.total_cpu_hours, summary.estimated_cpu_hours),
        "wall_minutes": _estimate_error(summary.wall_minutes, summary.estimated_wall_minutes),
        "disk_gb": _estimate_error(summary.disk_usage_gb, summary.estimated_disk_gb),
    }
    return RunMetrics(
        run_id=summary.run_id,
        closure_at_1=accepted_index == 0,
        overall_closure_at_1=accepted,
        eligible_coverage=len(covered) / len(eligible) if eligible else 0.0,
        abstain_rate=sum(execution.plan.abstained for execution in ordered) / len(ordered) if ordered else 0.0,
        trials_to_closure=accepted_index + 1 if accepted else None,
        rollback_rate=rollbacks / len(ordered) if ordered else 0.0,
        residual_wns_ps=min((metrics.wns_ps for checks in timing.values() for metrics in checks.values()), default=0.0),
        residual_tns_ps=sum(metrics.tns_ps for checks in timing.values() for metrics in checks.values()),
        residual_nvp=sum(metrics.nvp for checks in timing.values() for metrics in checks.values()),
        residual_mae_ps=mae_numerator / weighted_count if weighted_count else 0.0,
        residual_p90_ps=weighted_quantile(absolute_residuals, 0.90) or 0.0,
        residual_p95_ps=weighted_quantile(absolute_residuals, 0.95) or 0.0,
        residual_sample_count=int(weighted_count),
        interval_coverage=interval_hits / interval_count if interval_count else None,
        interval_sample_count=interval_count,
        false_termination_rate=None,
        false_termination_evaluable_count=0,
        wrong_continue_cost_cpu_hours=wrong_continue,
        cpu_hours=summary.total_cpu_hours,
        wall_minutes=summary.wall_minutes,
        saved_compute_cpu_hours=summary.saved_compute_cpu_hours,
        area_increase_pct=side_effects.area_increase_pct if side_effects else 0.0,
        total_power_increase_pct=side_effects.total_power_increase_pct if side_effects else 0.0,
        buffer_count=side_effects.buffer_count if side_effects else 0,
        displacement_um=side_effects.displacement_um if side_effects else 0.0,
        eco_flow_count=summary.eco_flow_count,
        peak_mock_jobs=summary.peak_parallel_trials,
        peak_disk_gb=summary.disk_usage_gb,
        peak_cpu_cores=summary.peak_parallel_trials,
        peak_ram_gb=summary.peak_parallel_trials * 0.25,
        peak_dmsa_workers=1 if ordered else 0,
        peak_license_tokens={"mock": 1 if ordered and summary.status != "PLAN_ONLY" else 0},
        peak_machine_count=summary.peak_machine_count,
        queue_minutes=summary.queue_minutes,
        expired_lease_count=summary.expired_lease_count,
        resource_estimate_error=estimate_error,
        resource_estimate_absolute_error={key: abs(value) for key, value in estimate_error.items()},
        orphan_job_count=summary.orphan_job_count,
        real_license_count=summary.real_license_count,
    )
