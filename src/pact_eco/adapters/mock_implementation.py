"""Deterministic checkpointed Mock Implementation with action-level fidelity."""

from __future__ import annotations

from dataclasses import dataclass, field

from pact_eco.adapters.mock_truth import MockTruth
from pact_eco.errors import SimulatedCrashError, StateTransitionError, ToolExecutionError, diagnostic
from pact_eco.models.action import ChangeSet, ECOAction, ExecutionStatus
from pact_eco.models.base import SchemaModel
from pact_eco.models.qor import CheckpointObservation, PlanEvaluation, PreflightReport, QoRSideEffects, TimingMetrics
from pact_eco.models.trial import PhysicalPolicy
from pact_eco.utils.ids import stable_digest, stable_id

_CHECKPOINTS = ["after_apply", "after_legalization", "after_route", "after_extraction"]


class ImplementationDB(SchemaModel):
    job_id: str
    trial_id: str
    plan_id: str
    change_set: ChangeSet
    checkpoint: str
    actions: list[ECOAction]
    predicted_evaluation: PlanEvaluation
    rescue_count: int = 0
    rescue_succeeded: bool = False
    rescue_target_check: str | None = None
    synthetic: bool = True


@dataclass
class _Job:
    job_id: str
    change_set: ChangeSet
    predicted_evaluation: PlanEvaluation
    checkpoint: str = "created"
    actions: list[ECOAction] = field(default_factory=list)
    active: bool = True
    failed: bool = False
    history: list[str] = field(default_factory=list)
    rescue_count: int = 0
    rescue_succeeded: bool = False
    rescue_target_check: str | None = None
    rescue_usage: dict[str, float] = field(default_factory=dict)


class MockImplementationAdapter:
    def __init__(self, predicted_evaluation: PlanEvaluation, truth: MockTruth, trial_id: str) -> None:
        self.predicted_evaluation = predicted_evaluation
        self.trial_id = trial_id
        self.truth = truth
        self.jobs: dict[str, _Job] = {}
        self.apply_execution_count = 0
        self.stop_calls: list[str] = []

    def preflight(self, change_set: ChangeSet, policy: PhysicalPolicy) -> PreflightReport:
        issues = []
        if not change_set.actions:
            issues.append("Change set has no actions")
        if change_set.fidelity != "L2":
            issues.append("Implementation requires an L2 change set")
        if any(action.region in policy.excluded_regions for action in change_set.actions):
            issues.append("Change set violates excluded-region policy")
        return PreflightReport(
            accepted=not issues,
            issues=issues,
            required_capabilities=["mock_apply", "mock_legalize", "mock_route", "mock_extract"],
        )

    def apply(self, change_set: ChangeSet, checkpoint: str) -> str:
        del checkpoint  # The immutable baseline ArtifactRef is represented by the change-set ID.
        job_id = stable_id("job", change_set.change_set_id, change_set.content_hash)
        if job_id in self.jobs:
            return job_id
        actions = self._executed_actions(change_set)
        self.jobs[job_id] = _Job(
            job_id=job_id,
            change_set=change_set.model_copy(deep=True),
            predicted_evaluation=self.predicted_evaluation.model_copy(deep=True),
            checkpoint="after_apply",
            actions=actions,
            history=["after_apply"],
        )
        self.apply_execution_count += 1
        self._maybe_crash(self.jobs[job_id])
        return job_id

    def legalize(self, job_id: str) -> str:
        job = self._job_for_stage(job_id, "after_apply")
        if self.truth.implementation_failure == "buffer_legalization_failure" and any(
            action.action_type.value == "buffer_insertion" for action in job.actions
        ):
            for action in job.actions:
                if action.action_type.value == "buffer_insertion":
                    action.execution_status = ExecutionStatus.FAILED
                    action.actual_execution_fields = {"failure": "no_legal_site", "contract_compliant": False}
            job.failed = True
            job.active = False
            raise ToolExecutionError(
                diagnostic(
                    "PACT-TOOL-001",
                    "Mock buffer legalization failed because no legal site is available.",
                    trial_id=self.trial_id,
                    checkpoint="after_legalization",
                    evidence={"job_id": job_id, "failure": "buffer_legalization_failure"},
                    impact={"baseline": "unchanged", "trial": "rolled_back"},
                    recommended_actions=["Exclude the congested region or use low-disruption sizing."],
                    recovery_command="pact-eco recover --run runs/<run_id> --mode safe",
                    owner="user",
                )
            )
        self._advance(job, "after_legalization")
        return job_id

    def route(self, job_id: str) -> str:
        job = self._job_for_stage(job_id, "after_legalization")
        if self.truth.implementation_failure == "route_failure":
            job.failed = True
            job.active = False
            raise self._stage_error("PACT-TOOL-002", "Mock route failed", job_id, "after_route")
        self._advance(job, "after_route")
        return job_id

    def extract(self, job_id: str) -> str:
        job = self._job_for_stage(job_id, "after_route")
        if self.truth.implementation_failure == "extraction_failure":
            job.failed = True
            job.active = False
            raise self._stage_error("PACT-TOOL-003", "Mock extraction failed", job_id, "after_extraction")
        self._advance(job, "after_extraction")
        return job_id

    def observe_qor(self, job_id: str, checkpoint: str) -> CheckpointObservation:
        job = self._require_job(job_id)
        if checkpoint not in job.history:
            raise StateTransitionError(
                diagnostic(
                    "PACT-STATE-011",
                    f"Checkpoint {checkpoint} is not yet available for {job_id}.",
                    evidence={"released_checkpoints": job.history},
                    recommended_actions=["Wait for the stage callback; do not read future Mock truth."],
                    owner="platform",
                )
            )
        completion = float(_CHECKPOINTS.index(checkpoint) + 1) / len(_CHECKPOINTS)
        side_effects = None
        if checkpoint != "after_apply":
            side_effects = self.truth.checkpoint_side_effects.get(checkpoint) or job.predicted_evaluation.side_effects.model_copy(
                update={"displacement_um": job.predicted_evaluation.side_effects.displacement_um * 1.05}
            )
            if job.rescue_count:
                side_effects = side_effects.model_copy(update={"eco_flow_count": job.rescue_count + 1})
        partial_qor = {
            "information_completion": completion,
            "setup_wns_ps": min(
                metrics.wns_ps for checks in job.predicted_evaluation.timing.values()
                for name, metrics in checks.items() if name == "setup"
            ),
            "hold_wns_ps": min(
                metrics.wns_ps for checks in job.predicted_evaluation.timing.values()
                for name, metrics in checks.items() if name == "hold"
            ),
            "change_set_fidelity_violation": float(any(
                action.execution_status == ExecutionStatus.FAILED
                or action.actual_execution_fields.get("contract_compliant") is False
                for action in job.actions
            )),
        }
        for check, value in self.truth.checkpoint_wns.get(checkpoint, {}).items():
            if check not in {"setup", "hold"}:
                raise ValueError(f"Unsupported Mock checkpoint timing check: {check}")
            partial_qor[f"{check}_wns_ps"] = value
        if checkpoint == "after_extraction" and not job.rescue_count:
            partial_qor["rescue_residual_ps"] = self.truth.rescue_residual_ps
            if self.truth.rescue_residual_ps > 0.0:
                partial_qor.update({
                    "rescue_cpu_hours": self.truth.rescue_cpu_hours,
                    "rescue_wall_minutes": self.truth.rescue_wall_minutes,
                    "rescue_disk_gb": self.truth.rescue_disk_gb,
                })
        return CheckpointObservation(
            observation_id=stable_id("obs", job_id, checkpoint),
            job_id=job_id,
            checkpoint=checkpoint,
            released_checkpoints=list(job.history),
            action_fidelity=[action.model_copy(deep=True) for action in job.actions],
            side_effects=side_effects,
            partial_qor=partial_qor,
            residual_summary={},
            complete=checkpoint == "after_extraction",
        )

    def rescue(self, job_id: str, action: ECOAction) -> dict[str, float]:
        """Execute one additional synthetic low-disruption flow on the same job."""

        job = self._require_job(job_id)
        if job.checkpoint != "after_extraction" or job.failed:
            raise StateTransitionError(
                diagnostic(
                    "PACT-STATE-026",
                    "Rescue requires a successful after_extraction checkpoint.",
                    evidence={"job_id": job_id, "checkpoint": job.checkpoint},
                    owner="platform",
                )
            )
        if job.rescue_count >= 1:
            raise StateTransitionError(
                diagnostic(
                    "PACT-STATE-003",
                    "Mock implementation cannot execute more than one rescue flow.",
                    evidence={"job_id": job_id, "rescue_flows_used": job.rescue_count},
                    owner="user",
                )
            )
        job.rescue_count += 1
        job.rescue_target_check = action.target_check
        job.rescue_succeeded = self.truth.rescue_outcome == "success"
        executed = action.model_copy(deep=True)
        executed.execution_status = (
            ExecutionStatus.FULLY_APPLIED if job.rescue_succeeded else ExecutionStatus.FAILED
        )
        executed.actual_execution_fields = {
            "rescue_flow": True,
            "contract_compliant": job.rescue_succeeded,
        }
        if not job.rescue_succeeded:
            executed.actual_execution_fields["failure"] = "synthetic_rescue_failure"
        job.actions.append(executed)
        job.history.append("rescue_after_extraction")
        job.rescue_usage = {
            "rescue_cpu_hours": self.truth.rescue_cpu_hours,
            "rescue_wall_minutes": self.truth.rescue_wall_minutes,
            "rescue_disk_gb": self.truth.rescue_disk_gb,
            "rescue_flow_count": float(job.rescue_count),
            "rescue_succeeded": float(job.rescue_succeeded),
        }
        if job.rescue_succeeded:
            job.predicted_evaluation = self._evaluation_with_rescue(job.predicted_evaluation, action)
        actions = sorted(job.actions, key=lambda item: item.action_id)
        content_hash = stable_digest(
            job.change_set.plan_id,
            [item.model_dump(mode="json", exclude={"score", "selection_reason"}) for item in actions],
        )
        job.change_set = ChangeSet(
            change_set_id=stable_id("chg", job.change_set.plan_id, content_hash),
            plan_id=job.change_set.plan_id,
            actions=actions,
            content_hash=content_hash,
            synthetic=True,
        )
        if self.truth.crash_during_rescue:
            raise SimulatedCrashError(
                diagnostic(
                    "PACT-STATE-027",
                    "Injected Mock crash during rescue; trial resources require safe recovery.",
                    evidence={"job_id": job_id, "rescue_flows_used": job.rescue_count},
                    impact={"baseline": "unchanged", "active_job": "requires_reconciliation"},
                    recommended_actions=["Run safe recovery; do not start a second rescue blindly."],
                    recovery_command="pact-eco recover --run runs/<run_id> --mode safe",
                    can_resume=True,
                    owner="platform",
                )
            )
        return dict(job.rescue_usage)

    def get_action_fidelity(self, job_id: str) -> list[ECOAction]:
        return [action.model_copy(deep=True) for action in self._require_job(job_id).actions]

    def get_rescue_usage(self, job_id: str) -> dict[str, float]:
        return dict(self._require_job(job_id).rescue_usage)

    def get_db(self, job_id: str) -> ImplementationDB:
        job = self._require_job(job_id)
        if job.checkpoint != "after_extraction" or job.failed:
            raise StateTransitionError(
                diagnostic(
                    "PACT-STATE-012",
                    "Signoff requires a successful after_extraction checkpoint.",
                    evidence={"job_id": job_id, "checkpoint": job.checkpoint},
                    recommended_actions=["Complete extraction before signoff."],
                    owner="platform",
                )
            )
        return ImplementationDB(
            job_id=job.job_id,
            trial_id=self.trial_id,
            plan_id=job.change_set.plan_id,
            change_set=job.change_set,
            checkpoint=job.checkpoint,
            actions=self.get_action_fidelity(job_id),
            predicted_evaluation=job.predicted_evaluation,
            rescue_count=job.rescue_count,
            rescue_succeeded=job.rescue_succeeded,
            rescue_target_check=job.rescue_target_check,
        )

    def restore(self, change_set: ChangeSet, checkpoint: str) -> str:
        """Restore a persisted Mock checkpoint without repeating ECO apply."""

        job_id = stable_id("job", change_set.change_set_id, change_set.content_hash)
        if job_id not in self.jobs:
            if checkpoint not in _CHECKPOINTS:
                raise ValueError("invalid restore checkpoint")
            index = _CHECKPOINTS.index(checkpoint)
            self.jobs[job_id] = _Job(
                job_id=job_id,
                change_set=change_set.model_copy(deep=True),
                predicted_evaluation=self.predicted_evaluation.model_copy(deep=True),
                checkpoint=checkpoint,
                actions=self._executed_actions(change_set),
                history=_CHECKPOINTS[: index + 1],
            )
        return job_id

    def stop(self, job_id: str, reason: str) -> None:
        del reason
        job = self._require_job(job_id)
        self.stop_calls.append(job_id)
        job.active = False

    @property
    def active_job_ids(self) -> list[str]:
        return sorted(job_id for job_id, job in self.jobs.items() if job.active)

    @staticmethod
    def _evaluation_with_rescue(predicted: PlanEvaluation, action: ECOAction) -> PlanEvaluation:
        slacks = {
            endpoint: {
                scenario: slack.model_copy(update={
                    check: getattr(slack, check) + action.predicted_effects.get(scenario, {}).get(check, 0.0)
                    for check in ("setup", "hold")
                })
                for scenario, slack in scenario_values.items()
            }
            if endpoint in action.target_endpoints else {
                scenario: slack.model_copy(deep=True) for scenario, slack in scenario_values.items()
            }
            for endpoint, scenario_values in predicted.predicted_slacks.items()
        }
        timing = {
            scenario: {
                check: TimingMetrics.from_slacks(
                    [getattr(slacks[endpoint][scenario], check) for endpoint in slacks],
                    predicted.timing[scenario][check].margin_ps,
                )
                for check in ("setup", "hold")
            }
            for scenario in predicted.timing
        }
        side_values = predicted.side_effects.model_dump()
        for field in (
            "area_increase_pct", "total_power_increase_pct", "leakage_power_increase_pct",
            "dynamic_power_increase_pct", "buffer_count", "displacement_um",
        ):
            side_values[field] += getattr(action.predicted_costs, field)
        side_values["eco_flow_count"] += 1
        return predicted.model_copy(update={
            "predicted_slacks": slacks,
            "timing": timing,
            "side_effects": QoRSideEffects.model_validate(side_values),
        })

    def _executed_actions(self, change_set: ChangeSet) -> list[ECOAction]:
        actions = []
        for action in change_set.actions:
            executed = action.model_copy(deep=True)
            if action.action_type in self.truth.substitution_action_types:
                executed.execution_status = ExecutionStatus.APPLIED_WITH_SUBSTITUTION
                executed.actual_execution_fields = {
                    "substitution": "synthetic_compatible_cell",
                    "contract_compliant": True,
                }
            else:
                executed.execution_status = ExecutionStatus.FULLY_APPLIED
            actions.append(executed)
        return actions

    def _advance(self, job: _Job, checkpoint: str) -> None:
        job.checkpoint = checkpoint
        job.history.append(checkpoint)
        self._maybe_crash(job)

    def _maybe_crash(self, job: _Job) -> None:
        if self.truth.crash_at_checkpoint == job.checkpoint:
            raise SimulatedCrashError(
                diagnostic(
                    "PACT-STATE-010",
                    f"Injected Mock crash at {job.checkpoint}; recovery state was preserved.",
                    checkpoint=job.checkpoint,
                    evidence={"job_id": job.job_id},
                    impact={"baseline": "unchanged", "active_job": "requires_reconciliation"},
                    recommended_actions=["Run safe recovery; do not repeat ECO apply blindly."],
                    recovery_command="pact-eco recover --run runs/<run_id> --mode safe",
                    can_resume=True,
                    owner="platform",
                )
            )

    def _job_for_stage(self, job_id: str, expected: str) -> _Job:
        job = self._require_job(job_id)
        if job.checkpoint == expected:
            return job
        later = _CHECKPOINTS[_CHECKPOINTS.index(expected) + 1 :]
        if job.checkpoint in later:
            return job
        raise StateTransitionError(
            diagnostic(
                "PACT-STATE-013",
                f"Illegal implementation stage from {job.checkpoint}; expected {expected}.",
                evidence={"job_id": job_id},
                recommended_actions=["Resume from the last confirmed checkpoint."],
                owner="platform",
            )
        )

    def _require_job(self, job_id: str) -> _Job:
        if job_id not in self.jobs:
            raise StateTransitionError(
                diagnostic(
                    "PACT-STATE-014",
                    f"Unknown implementation job {job_id}.",
                    recommended_actions=["Reconcile persisted jobs before retrying."],
                    owner="platform",
                )
            )
        return self.jobs[job_id]

    @staticmethod
    def _stage_error(code: str, summary: str, job_id: str, checkpoint: str) -> ToolExecutionError:
        return ToolExecutionError(
            diagnostic(
                code,
                summary,
                checkpoint=checkpoint,
                evidence={"job_id": job_id},
                impact={"baseline": "unchanged", "trial": "rolled_back"},
                recommended_actions=["Inspect the synthetic failure and recover safely."],
                recovery_command="pact-eco recover --run runs/<run_id> --mode safe",
                owner="platform",
            )
        )
