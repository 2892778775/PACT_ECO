"""M2 verified execution, M3 portfolio resources, and M4 checkpoint control."""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from pact_eco.adapters.mock_implementation import MockImplementationAdapter
from pact_eco.adapters.mock_signoff import MockSignoffAdapter
from pact_eco.adapters.risk import MockRiskAdapter
from pact_eco.adapters.mock_truth import MockTruth
from pact_eco.artifacts.local_store import LocalArtifactStore
from pact_eco.artifacts.refs import ArtifactRef
from pact_eco.config import dump_yaml
from pact_eco.errors import (
    ConfigError,
    ResourceError,
    SimulatedCrashError,
    StateTransitionError,
    ToolExecutionError,
    VerifierRejectedError,
    diagnostic,
)
from pact_eco.history.residuals import records_from_execution
from pact_eco.history.store import open_trial_store
from pact_eco.history.warm_start import WarmStartService
from pact_eco.metrics.report import RunMetrics, build_run_metrics
from pact_eco.models.action import ChangeSet
from pact_eco.models.config import RunConfig
from pact_eco.models.contract import QoRContract
from pact_eco.models.manifest import DesignManifest
from pact_eco.models.orchestration import (
    ExecutionReceipt,
    FlowObservation,
    FlowRequest,
    FlowStageSpec,
)
from pact_eco.models.qor import SignoffResult
from pact_eco.models.risk import RiskGate
from pact_eco.models.trial import (
    RepairPlan,
    RescuePolicy,
    RunSummary,
    RuntimeBudget,
    StopDecision,
    TrialConfig,
    TrialRecord,
    TrialStatus,
)
from pact_eco.ops.diagnostics import DiagnosticAdvisor
from pact_eco.ops.events import EventLogger
from pact_eco.ops.recovery import JournalStore, RunJournal, RunLock
from pact_eco.orchestration.local import LocalOrchestrator, make_observation, observation_hash
from pact_eco.orchestration.mock_isf import MockISFAdapter
from pact_eco.planner.portfolio import build_repair_plan
from pact_eco.planner.scheduler import PortfolioScheduler
from pact_eco.resources.estimator import ResourceEstimate, ResourceEstimator
from pact_eco.resources.scheduler import ResourceScheduler
from pact_eco.stopping.policy import StoppingPolicy
from pact_eco.stopping.rescue import RescueController
from pact_eco.verifier.incumbent import IncumbentSelection, IncumbentSelector
from pact_eco.verifier.rollback import RollbackManager
from pact_eco.verifier.verifier import IndependentVerifier

_CHECKPOINT_STATUS = {
    "after_apply": TrialStatus.APPLYING,
    "after_legalization": TrialStatus.LEGALIZING,
    "after_route": TrialStatus.ROUTING,
    "after_extraction": TrialStatus.EXTRACTING,
    "after_signoff": TrialStatus.SIGNOFF,
}
_STAGE_ORDER = ["ECO_APPLY", "LEGALIZE", "ROUTE", "EXTRACT", "SIGNOFF"]


@dataclass
class TrialExecution:
    plan: RepairPlan
    record: TrialRecord
    signoff: SignoffResult | None = None
    receipt: ExecutionReceipt | None = None
    error: Exception | None = None
    events: list[tuple[str, dict, str | None]] = field(default_factory=list)
    implementation: MockImplementationAdapter | None = None
    orchestrator: LocalOrchestrator | None = None
    dynamic: bool = False
    plan_only: bool = False
    queue_minutes: float = 0.0
    extra_usage: dict[str, float] = field(default_factory=dict)


@dataclass
class RunExecution:
    run_dir: Path
    summary: RunSummary
    metrics: RunMetrics
    executions: list[TrialExecution]
    incumbent: IncumbentSelection | None


class MockTrialRunner:
    def __init__(
        self,
        *,
        design: DesignManifest,
        contract: QoRContract,
        config: RunConfig,
        plan: RepairPlan,
        truth: MockTruth,
        run_dir: Path,
        baseline_ref: ArtifactRef,
        journal_store: JournalStore,
        journal: RunJournal,
        resource_scheduler: ResourceScheduler | None = None,
        orchestrator_factory: Callable[[], LocalOrchestrator] | None = None,
        templates: list | None = None,
        incumbent: IncumbentSelection | None = None,
        safe_mode: bool = False,
    ) -> None:
        self.design = design
        self.contract = contract
        self.config = config
        self.plan = plan
        self.truth = truth
        self.run_dir = run_dir
        self.baseline_ref = baseline_ref
        self.journal_store = journal_store
        self.journal = journal
        self.resource_scheduler = resource_scheduler
        self.orchestrator_factory = orchestrator_factory
        self.templates = templates or []
        self.incumbent = incumbent
        self.safe_mode = safe_mode
        self.stopping = (
            StoppingPolicy(plan=plan, contract=contract, config=config, safe_mode=safe_mode)
            if plan.combined_l2 is not None else None
        )
        self.rescue = RescueController(plan=plan, contract=contract, config=config, templates=self.templates)
        self.trial_dir = run_dir / "trials" / plan.trial_id
        self.rollback = RollbackManager()
        self.risk_adapter = MockRiskAdapter(config.risk)

    def execute(self, *, resume: bool = False, plan_only: bool = False) -> TrialExecution:
        record = self._new_record()
        execution = TrialExecution(plan=self.plan, record=record, plan_only=plan_only)
        self._write_plan()
        if plan_only or self.config.resources.profile == "plan_only":
            record.transition_to(TrialStatus.PLANNED)
            record.transition_to(TrialStatus.ABSTAINED)
            self.rollback.rollback(record, "Plan-only mode: no implementation lease or job was acquired")
            self._save_record(record)
            execution.events.append(("plan_only", {"reason": "resource_profile_or_license_fallback"}, record.trial_id))
            return execution
        if self.plan.abstained or not self.plan.change_set:
            record.transition_to(TrialStatus.PLANNED)
            record.transition_to(TrialStatus.ABSTAINED)
            self.rollback.rollback(record, "Planning abstained before implementation")
            self._save_record(record)
            execution.events.append(("trial_abstained", {"reasons": self.plan.abstain_reasons}, record.trial_id))
            return execution
        implementation = MockImplementationAdapter(self.plan.combined_l2, self.truth, self.plan.trial_id)
        signoff_adapter = MockSignoffAdapter(self.design, self.truth)
        orchestrator = self.orchestrator_factory() if self.orchestrator_factory else (
            MockISFAdapter() if self.config.run.execution_backend == "mock_isf" else LocalOrchestrator()
        )
        execution.implementation = implementation
        execution.orchestrator = orchestrator
        holder: dict[str, object] = {}
        slot_lease = None
        try:
            if self.resource_scheduler:
                slot_lease = self.resource_scheduler.reserve_trial(record.trial_id)
            record.transition_to(TrialStatus.PLANNED)
            record.transition_to(TrialStatus.DMSA_L1)
            record.transition_to(TrialStatus.DMSA_L2)
            if self._evaluate_risk_gate("after_dmsa_l2", record, execution):
                record.censored = True
                record.transition_to(TrialStatus.STOPPED)
                decision = record.decision_history[-1]
                execution.events.append(("early_stopped", decision.model_dump(mode="json"), record.trial_id))
                report = self.rollback.rollback(record, f"Candidate risk gate: {decision.reason}")
                execution.events.append(("rollback", report.model_dump(mode="json"), record.trial_id))
                self._save_record(record)
                return execution
            record.transition_to(TrialStatus.READY_FOR_IMPLEMENTATION)
            preflight = implementation.preflight(self.plan.change_set, self._trial_config().physical_policy)
            if not preflight.accepted:
                raise ToolExecutionError(
                    diagnostic(
                        "PACT-CAP-005",
                        "Implementation preflight rejected the change set.",
                        run_id=record.run_id,
                        trial_id=record.trial_id,
                        evidence={"issues": preflight.issues},
                        impact={"baseline": "unchanged", "remote_apply": "not_started"},
                        recommended_actions=["Correct the plan permissions and L2 fidelity before retrying."],
                        owner="user",
                    )
                )
            request = self._flow_request()
            handle = orchestrator.submit(request)
            holder["handle"] = handle
            if slot_lease and self.resource_scheduler:
                self.resource_scheduler.bind_job(slot_lease.lease_id, handle.job_id)
            execution.queue_minutes = float(getattr(orchestrator, "get_queue_minutes", lambda _: 0.0)(handle))
            if execution.queue_minutes > self.config.resources.max_wall_minutes:
                raise ResourceError(
                    diagnostic(
                        "PACT-RESOURCE-006",
                        "Orchestrator queue time exceeded the wall-time budget.",
                        run_id=record.run_id,
                        trial_id=record.trial_id,
                        evidence={"queue_minutes": execution.queue_minutes, "max_wall_minutes": self.config.resources.max_wall_minutes},
                        recommended_actions=["Exit by budget, reduce queued work, or explicitly increase max_wall_minutes."],
                        impact={"local_reservation": "released", "remote_apply": "not_started"},
                        owner="user",
                    )
                )
            self.journal_store.set_active_job(self.journal, record.trial_id, handle.job_id)
            change_ref = self._store_change_set(self.plan.change_set)
            orchestrator.register_artifacts(handle, [self.baseline_ref, change_ref])
            orchestrator.register_cancel_handler(
                handle.job_id,
                lambda *_: [implementation.stop(job_id, "flow cancellation") for job_id in implementation.active_job_ids],
            )
            self._register_handlers(orchestrator, implementation, signoff_adapter, holder)
            if resume:
                restored_observation = self._restore(
                    orchestrator, implementation, handle, record, holder, execution
                )
                if restored_observation and restored_observation.checkpoint == "after_route":
                    if self._evaluate_risk_gate(
                        "after_route", record, execution, observation=restored_observation
                    ):
                        return self._stop_active_trial(
                            record, execution, implementation, orchestrator, handle,
                            reason_prefix="Recovered route risk gate",
                        )
            while True:
                stage = orchestrator.next_stage(handle)
                if stage is None:
                    break
                observation = self._execute_stage(orchestrator, handle, stage, record, execution)
                if stage.stage_type == "SIGNOFF":
                    break
                # The observation is persisted before any M4 decision or next external stage.
                self._write_model(
                    self.trial_dir / "checkpoints" / f"{observation.checkpoint}.json",
                    observation,
                )
                risk_stop = self._evaluate_risk_gate(
                    "after_route", record, execution, observation=observation
                ) if observation.checkpoint == "after_route" else False
                if risk_stop or self._apply_checkpoint_policy(
                    observation, record, execution, implementation, orchestrator, handle, holder
                ):
                    return self._stop_active_trial(
                        record, execution, implementation, orchestrator, handle,
                        reason_prefix="Checkpoint stop",
                    )
            signoff = holder.get("signoff")
            if not isinstance(signoff, SignoffResult):
                raise StateTransitionError(
                    diagnostic(
                        "PACT-STATE-022",
                        "Flow completed without a complete SignoffResult.",
                        run_id=record.run_id,
                        trial_id=record.trial_id,
                        recommended_actions=["Recover from after_extraction and rerun signoff only."],
                        owner="platform",
                    )
                )
            record.actual_actions = implementation.get_action_fidelity(holder["implementation_job"])
            execution.signoff = signoff
            execution.receipt = self._execution_receipt(orchestrator, handle, execution)
            verdict = IndependentVerifier().apply_verdict(record, self.design, self.contract, signoff)
            execution.events.append(("verdict", verdict.model_dump(mode="json"), record.trial_id))
            if verdict.verdict == "REJECT":
                report = self.rollback.rollback(record, "Independent Verifier rejected final signoff")
                execution.events.append(("rollback", report.model_dump(mode="json"), record.trial_id))
            for job_id in implementation.active_job_ids:
                implementation.stop(job_id, "signoff complete")
            orchestrator.release(handle)
            self.journal_store.clear_active_job(self.journal, record.trial_id)
            self._write_model(self.trial_dir / "signoff.json", signoff)
            self._write_model(self.trial_dir / "execution_receipt.json", execution.receipt)
            self._save_record(record)
            return execution
        except Exception as error:
            if implementation.jobs:
                implementation_job = sorted(implementation.jobs)[0]
                record.actual_actions = implementation.get_action_fidelity(implementation_job)
                rescue_usage = implementation.get_rescue_usage(implementation_job)
                for name, value in rescue_usage.items():
                    execution.extra_usage[name] = execution.extra_usage.get(name, 0.0) + value
                if rescue_usage and self.resource_scheduler:
                    self.resource_scheduler.record_rescue(record.trial_id, rescue_usage)
            for job_id in implementation.active_job_ids:
                implementation.stop(job_id, "terminal exception cleanup")
            if holder.get("handle"):
                orchestrator.release(holder["handle"])
            self.journal_store.clear_active_job(self.journal, record.trial_id)
            if record.status not in {
                TrialStatus.ACCEPTED, TrialStatus.REJECTED, TrialStatus.STOPPED,
                TrialStatus.FAILED, TrialStatus.ABSTAINED,
            }:
                record.transition_to(TrialStatus.FAILED)
            if not record.rollback_complete:
                report = self.rollback.rollback(record, "Execution failed; baseline preserved")
                execution.events.append(("rollback", report.model_dump(mode="json"), record.trial_id))
            execution.error = error
            report = DiagnosticAdvisor.from_error(error, run_id=record.run_id, trial_id=record.trial_id)
            execution.events.append(("diagnostic", report.model_dump(mode="json"), record.trial_id))
            if isinstance(error, SimulatedCrashError):
                self.journal_store.mark(self.journal, "CRASHED", recovery_required=True)
            if holder.get("handle"):
                execution.receipt = self._execution_receipt(orchestrator, holder["handle"], execution)
                self._write_model(self.trial_dir / "execution_receipt.json", execution.receipt)
            self._save_record(record)
            return execution
        finally:
            if self.resource_scheduler:
                self.resource_scheduler.release_trial(record.trial_id)

    def _stop_active_trial(
        self,
        record: TrialRecord,
        execution: TrialExecution,
        implementation: MockImplementationAdapter,
        orchestrator: LocalOrchestrator,
        handle,
        *,
        reason_prefix: str,
    ) -> TrialExecution:
        record.censored = True
        record.transition_to(TrialStatus.STOPPED)
        decision = record.decision_history[-1]
        execution.events.append(("early_stopped", decision.model_dump(mode="json"), record.trial_id))
        report = self.rollback.rollback(record, f"{reason_prefix}: {decision.reason}")
        execution.events.append(("rollback", report.model_dump(mode="json"), record.trial_id))
        for job_id in implementation.active_job_ids:
            implementation.stop(job_id, "checkpoint early stop")
        orchestrator.cancel(handle, f"{reason_prefix}: {decision.reason}")
        orchestrator.release(handle)
        self.journal_store.clear_active_job(self.journal, record.trial_id)
        execution.receipt = self._execution_receipt(orchestrator, handle, execution, stopped=True)
        self._write_model(self.trial_dir / "execution_receipt.json", execution.receipt)
        self._save_record(record)
        return execution

    def _evaluate_risk_gate(
        self,
        gate: RiskGate,
        record: TrialRecord,
        execution: TrialExecution,
        *,
        observation: FlowObservation | None = None,
        change_set: ChangeSet | None = None,
    ) -> bool:
        policy = self.config.risk
        if policy.mode == "off" or (gate == "after_route" and not policy.post_route_enabled):
            return False
        report = self.risk_adapter.evaluate(
            trial_id=record.trial_id,
            gate=gate,
            attempt=record.rescue_flows_used,
            design=self.design,
            change_set=change_set or self.plan.change_set,
            evaluation=self.plan.combined_l2,
            observation=observation,
        )
        stem = "candidate" if gate == "after_dmsa_l2" else "post_route"
        if record.rescue_flows_used:
            stem = f"{stem}_rescue_{record.rescue_flows_used}"
        self._write_model(self.trial_dir / "risk_reports" / f"{stem}.json", report)
        execution.events.append(("risk_gate_evaluated", report.model_dump(mode="json"), record.trial_id))
        if not report.enforced:
            return False
        stop_domains = "+".join(
            assessment.domain for assessment in report.assessments if assessment.decision == "stop"
        )
        decision = StopDecision(
            decision="stop",
            reason=f"drc_ir_risk_gate:{stop_domains}",
            model_version=";".join(
                f"{domain}={version}" for domain, version in report.model_versions.items()
            ),
            shadow_only=False,
            checkpoint=gate,
        )
        record.decision_history.append(decision)
        execution.events.append(("stop_decision", decision.model_dump(mode="json"), record.trial_id))
        return True

    def _apply_checkpoint_policy(
        self,
        observation: FlowObservation,
        record: TrialRecord,
        execution: TrialExecution,
        implementation: MockImplementationAdapter,
        orchestrator: LocalOrchestrator,
        handle,
        holder: dict[str, object],
    ) -> bool:
        if self.stopping is None:
            return False
        deterministic = self.stopping.deterministic_stop(observation)
        if deterministic is not None:
            record.decision_history.append(deterministic)
            execution.events.append(("stop_decision", deterministic.model_dump(mode="json"), record.trial_id))
            return True

        residual = observation.qor.get("rescue_residual_ps", 0.0)
        if residual > 0.0:
            policy = record.config.rescue_policy
            should_check_budget = policy.enabled and record.rescue_flows_used < min(policy.max_flows_per_trial, 1)
            budget = self._rescue_budget(record, observation) if should_check_budget else {
                "allowed": False,
                "reason": "rescue_disabled_or_flow_limit",
            }
            selection = self.rescue.select(observation, record, budget=budget)
            record.decision_history.append(selection.decision)
            execution.events.append(("rescue_decision", selection.decision.model_dump(mode="json"), record.trial_id))
            if selection.action is not None:
                record.transition_to(TrialStatus.RESCUE_PENDING)
                execution.events.append(("rescue_started", {
                    "action_id": selection.action.action_id,
                    "action_type": selection.action.action_type.value,
                    "lease_reused": True,
                    "budget": budget,
                }, record.trial_id))
                record.transition_to(TrialStatus.DMSA_L2)
                rescue_change_set = self.plan.change_set.model_copy(update={
                    "actions": [*self.plan.change_set.actions, selection.action]
                })
                if self._evaluate_risk_gate(
                    "after_dmsa_l2", record, execution, change_set=rescue_change_set
                ):
                    return True
                record.transition_to(TrialStatus.READY_FOR_IMPLEMENTATION)
                record.transition_to(TrialStatus.APPLYING)
                usage = implementation.rescue(holder["implementation_job"], selection.action)
                for target in (TrialStatus.LEGALIZING, TrialStatus.ROUTING, TrialStatus.EXTRACTING):
                    record.transition_to(target)
                for name, value in usage.items():
                    execution.extra_usage[name] = execution.extra_usage.get(name, 0.0) + value
                execution.extra_usage["rescue_lease_reused"] = 1.0
                if self.resource_scheduler:
                    self.resource_scheduler.record_rescue(record.trial_id, usage)
                    self.resource_scheduler.heartbeat_for_trial(record.trial_id)
                orchestrator.heartbeat(handle)
                record.actual_actions = implementation.get_action_fidelity(holder["implementation_job"])
                self._write_json(self.trial_dir / "rescue.json", {
                    "action": selection.action.model_dump(mode="json"),
                    "actual_usage": usage,
                    "same_trial_lease": True,
                    "synthetic": True,
                })
                execution.events.append(("rescue_completed", {
                    "action_id": selection.action.action_id,
                    "actual_usage": usage,
                    "rescue_flows_used": record.rescue_flows_used,
                }, record.trial_id))
                return False

        probability = self.stopping.probability_decision(observation, incumbent=self.incumbent)
        if probability is not None:
            record.decision_history.append(probability)
            execution.events.append(("stop_decision", probability.model_dump(mode="json"), record.trial_id))
            return probability.decision == "stop" and not probability.shadow_only and self.stopping.mode == "enforce"
        return False

    def _rescue_budget(self, record: TrialRecord, observation: FlowObservation) -> dict[str, object]:
        if self.resource_scheduler:
            return self.resource_scheduler.check_rescue_budget(
                record.trial_id,
                cpu_hours=observation.qor.get("rescue_cpu_hours"),
                wall_minutes=observation.qor.get("rescue_wall_minutes"),
                disk_gb=observation.qor.get("rescue_disk_gb"),
            )
        rescue = self.config.rescue
        allowed = all(value > 0.0 for value in (
            rescue.max_cpu_hours, rescue.max_wall_minutes, rescue.max_disk_gb
        )) and all(observation.qor.get(name, limit) <= limit for name, limit in (
            ("rescue_cpu_hours", rescue.max_cpu_hours),
            ("rescue_wall_minutes", rescue.max_wall_minutes),
            ("rescue_disk_gb", rescue.max_disk_gb),
        ))
        return {"allowed": allowed, "reason": "within_same_trial_budget" if allowed else "rescue_budget_unavailable"}

    @staticmethod
    def _execution_receipt(orchestrator, handle, execution: TrialExecution, *, stopped: bool = False):
        receipt = orchestrator.get_execution_receipt(handle)
        usage = dict(receipt.actual_usage)
        rescue_cpu = execution.extra_usage.get("rescue_cpu_hours", 0.0)
        rescue_wall = execution.extra_usage.get("rescue_wall_minutes", 0.0)
        usage["cpu_hours"] = usage.get("cpu_hours", usage.get("stages_completed", 0.0) * 0.01) + rescue_cpu
        usage["wall_minutes"] = usage.get("wall_minutes", usage.get("stages_completed", 0.0) * 0.1) + rescue_wall
        usage.update(execution.extra_usage)
        usage["saved_compute_cpu_hours"] = (
            max(0.0, 5.0 - usage.get("stages_completed", 0.0)) * 0.01 if stopped else 0.0
        )
        return receipt.model_copy(update={"actual_usage": usage})

    def _execute_stage(self, orchestrator, handle, stage, record, execution) -> FlowObservation:
        checkpoint = next(
            checkpoint for checkpoint, stage_id in self._checkpoint_map().items() if stage_id == stage.stage_id
        )
        target = _CHECKPOINT_STATUS[checkpoint]
        if record.status != target:
            record.transition_to(target)
        observation = orchestrator.execute_next(handle)
        orchestrator.heartbeat(handle)
        if self.resource_scheduler:
            self.resource_scheduler.record_stage(record.trial_id)
            self.resource_scheduler.heartbeat_for_trial(record.trial_id)
        self.journal_store.record_checkpoint(self.journal, record.trial_id, checkpoint, observation.event_hash)
        execution.events.append(("checkpoint", observation.model_dump(mode="json"), record.trial_id))
        if stage.stage_type != "SIGNOFF":
            execution.record.checkpoint_qor_refs.append(observation.observation_id)
        return observation

    def _register_handlers(self, orchestrator, implementation, signoff_adapter, holder) -> None:
        checkpoint_by_stage = {stage_id: checkpoint for checkpoint, stage_id in self._checkpoint_map().items()}

        def handler(stage: FlowStageSpec, request: FlowRequest) -> FlowObservation:
            handle = holder["handle"]
            if stage.stage_type == "ECO_APPLY":
                job_id = implementation.apply(self.plan.change_set, request.baseline_ref)
                holder["implementation_job"] = job_id
            elif stage.stage_type == "LEGALIZE":
                job_id = implementation.legalize(holder["implementation_job"])
            elif stage.stage_type == "ROUTE":
                job_id = implementation.route(holder["implementation_job"])
            elif stage.stage_type == "EXTRACT":
                job_id = implementation.extract(holder["implementation_job"])
            elif stage.stage_type == "SIGNOFF":
                signoff = signoff_adapter.run_full_signoff(
                    implementation.get_db(holder["implementation_job"]), self.contract
                )
                holder["signoff"] = signoff
                qor = self._flatten_signoff(signoff)
                return make_observation(handle.job_id, stage.stage_id, 0, "after_signoff", qor)
            else:
                raise ValueError(f"Unsupported Mock stage {stage.stage_type}")
            observation = implementation.observe_qor(job_id, checkpoint_by_stage[stage.stage_id])
            qor = dict(observation.partial_qor)
            if observation.side_effects is not None:
                qor.update(observation.side_effects.model_dump(mode="json"))
            return make_observation(
                handle.job_id,
                stage.stage_id,
                0,
                observation.checkpoint,
                qor,
            )

        for stage_type in _STAGE_ORDER:
            orchestrator.register_handler(stage_type, handler)

    def _restore(self, orchestrator, implementation, handle, record, holder, execution) -> FlowObservation | None:
        checkpoints = self.journal.completed_checkpoints.get(record.trial_id, [])
        implementation_checkpoints = [
            checkpoint for checkpoint in checkpoints if checkpoint in _CHECKPOINT_STATUS and checkpoint != "after_signoff"
        ]
        if not implementation_checkpoints:
            return None
        latest = implementation_checkpoints[-1]
        implementation.restore(self.plan.change_set, latest)
        holder_job = implementation.active_job_ids[0]
        # Restore the job mapping without invoking ECO apply again.
        orchestrator.jobs[handle.job_id].observations = []
        orchestrator.resume(handle, latest)
        stage_id = self._checkpoint_map()[latest]
        sequence = next(index for index, stage in enumerate(self._stages()) if stage.stage_id == stage_id)
        restored = implementation.observe_qor(holder_job, latest)
        restored_qor = dict(restored.partial_qor)
        if restored.side_effects is not None:
            restored_qor.update(restored.side_effects.model_dump(mode="json"))
        expected = make_observation(
            handle.job_id,
            stage_id,
            0,
            latest,
            restored_qor,
        ).model_copy(update={"sequence": sequence})
        expected.event_hash = observation_hash(expected)
        if self.journal.checkpoint_hashes[record.trial_id][latest] != expected.event_hash:
            raise StateTransitionError(
                diagnostic(
                    "PACT-STATE-019",
                    "Persisted checkpoint hash does not match restored Mock state.",
                    run_id=record.run_id,
                    trial_id=record.trial_id,
                    checkpoint=latest,
                    recommended_actions=["Preserve evidence and recover from an earlier verified checkpoint."],
                    owner="platform",
                )
            )
        for checkpoint in implementation_checkpoints:
            target = _CHECKPOINT_STATUS[checkpoint]
            if record.status != target:
                record.transition_to(target)
        # The handler closure discovers the restored implementation job here.
        holder["implementation_job"] = holder_job
        execution.events.append(("checkpoint_restored", {"checkpoint": latest}, record.trial_id))
        return expected

    def _new_record(self) -> TrialRecord:
        return TrialRecord(
            run_id=self.plan.run_id,
            iteration_id="iteration_001",
            trial_id=self.plan.trial_id,
            plan_id=self.plan.plan_id,
            baseline_id=self.plan.baseline_id,
            config=self._trial_config(),
            contract_hash=self.contract.content_hash,
            tool_versions={"mock_dmsa": "1.0.0", "mock_implementation": "1.0.0", "mock_signoff": "1.0.0"},
            model_versions={
                **self.plan.model_versions,
                **({
                    f"risk_{domain}": version
                    for domain, version in self.risk_adapter.model_versions.items()
                } if self.config.risk.mode != "off" else {}),
            },
            candidate_count=len(self.plan.candidate_actions),
            internal_iteration_count=1,
            l1_evaluation_refs=[self.plan.combined_l1.evaluation_id],
            l2_evaluation_refs=[self.plan.combined_l2.evaluation_id],
            synthetic=True,
        )

    def _trial_config(self) -> TrialConfig:
        return TrialConfig(
            trial_id=self.plan.trial_id,
            baseline_id=self.plan.baseline_id,
            config_source="m2_trial_runner",
            seed=self.config.run.seed,
            allowed_methods=[action.value for action in self.config.repair.allowed_methods],
            rescue_policy=RescuePolicy(
                enabled=self.config.rescue.enabled,
                max_flows_per_trial=self.config.rescue.max_flows_per_trial,
                allowed_actions=[action.value for action in self.config.rescue.allowed_actions],
                reserve_area_pct=self.config.rescue.reserve_area_pct,
                reserve_power_pct=self.config.rescue.reserve_power_pct,
                max_cpu_hours=self.config.rescue.max_cpu_hours,
                max_wall_minutes=self.config.rescue.max_wall_minutes,
                max_disk_gb=self.config.rescue.max_disk_gb,
            ),
            risk_policy=self.config.risk.model_copy(deep=True),
            runtime_budget=RuntimeBudget(
                max_wall_minutes=self.config.resources.max_wall_minutes,
                max_cpu_hours=self.config.resources.max_total_cpu_hours,
                max_dmsa_workers=self.config.resources.max_dmsa_workers,
            ),
            model_versions=self.plan.model_versions,
        )

    def _flow_request(self) -> FlowRequest:
        return FlowRequest(
            request_id=f"freq_{self.plan.trial_id}",
            run_id=self.plan.run_id,
            trial_id=self.plan.trial_id,
            plan_id=self.plan.plan_id,
            idempotency_key=f"{self.plan.run_id}/{self.plan.trial_id}/attempt_00",
            baseline_ref=self.baseline_ref.artifact_id,
            change_set_ref=self.plan.change_set.change_set_id,
            contract_hash=self.contract.content_hash,
            stages=self._stages(),
            checkpoint_map=self._checkpoint_map(),
            resource_policy_ref=f"resource_{self.plan.trial_id}",
            callback_policy={
                "events": ["stage_started", "checkpoint_qor", "stage_finished", "stage_failed"],
                "allow_out_of_order": False,
            },
            labels={"synthetic": True},
        )

    @staticmethod
    def _stages() -> list[FlowStageSpec]:
        requirements = {
            "ECO_APPLY": ["execution_receipt", "action_fidelity"],
            "LEGALIZE": ["checkpoint_qor", "checkpoint_db"],
            "ROUTE": ["checkpoint_qor", "checkpoint_db"],
            "EXTRACT": ["checkpoint_qor", "rc_db"],
            "SIGNOFF": ["signoff_report"],
        }
        ids = {"ECO_APPLY": "apply", "LEGALIZE": "legalize", "ROUTE": "route", "EXTRACT": "extract", "SIGNOFF": "signoff"}
        return [
            FlowStageSpec(
                stage_id=ids[stage_type],
                stage_type=stage_type,
                input_refs=["art_baseline"] if stage_type == "ECO_APPLY" else [],
                output_requirements=requirements[stage_type],
            )
            for stage_type in _STAGE_ORDER
        ]

    @staticmethod
    def _checkpoint_map() -> dict[str, str]:
        return {
            "after_apply": "apply",
            "after_legalization": "legalize",
            "after_route": "route",
            "after_extraction": "extract",
            "after_signoff": "signoff",
        }

    def _store_change_set(self, change_set: ChangeSet) -> ArtifactRef:
        store = LocalArtifactStore(self.run_dir / "artifacts")
        return store.put_json(
            change_set.change_set_id,
            "change_set",
            change_set.model_dump(mode="json"),
        )

    def _write_plan(self) -> None:
        self._write_model(self.run_dir / "plans" / f"{self.plan.plan_id}.json", self.plan)

    def _save_record(self, record: TrialRecord) -> None:
        self._write_model(self.trial_dir / "trial_record.json", record)

    @staticmethod
    def _write_model(path: Path, model) -> None:
        MockTrialRunner._write_json(path, model.model_dump(mode="json"))

    @staticmethod
    def _write_json(path: Path, value: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
        temporary = path.with_suffix(path.suffix + ".tmp")
        with temporary.open("wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)

    @staticmethod
    def _flatten_signoff(signoff: SignoffResult) -> dict[str, float]:
        return {
            f"{scenario}/{check}/{name}": value
            for scenario, checks in signoff.timing.items()
            for check, metrics in checks.items()
            for name, value in metrics.model_dump().items()
        }


class MockRunEngine:
    def __init__(
        self,
        *,
        design: DesignManifest,
        contract: QoRContract,
        config: RunConfig,
        templates: list,
        truth: MockTruth | None = None,
        output_root: str | Path | None = None,
        orchestrator_factory: Callable[[], LocalOrchestrator] | None = None,
    ) -> None:
        self.design = design
        self.contract = contract
        self.config = config
        self.templates = templates
        self.truth = truth or MockTruth()
        self.output_root = Path(output_root or config.run.output_dir)
        self.orchestrator_factory = orchestrator_factory

    def run(self, template_names: list[str] | None = None, *, parallel: bool = False, resume: bool = False) -> RunExecution:
        default_portfolio = template_names is None
        names = list(template_names or self.config.planner.initial_templates)
        initial_warm_start = (
            WarmStartService(
                design=self.design, contract=self.contract, config=self.config
            ).load()
            if self.config.history.enabled and default_portfolio else None
        )
        if initial_warm_start is not None:
            names = initial_warm_start.portfolio(names)
        if not names:
            raise ConfigError(
                diagnostic("PACT-CFG-011", "Portfolio cannot be empty.", owner="user")
            )
        if len(names) > self.config.run.max_trials:
            raise ConfigError(
                diagnostic(
                    "PACT-RESOURCE-004",
                    "Requested trial count exceeds max_trials.",
                    recommended_actions=["Reduce explicit templates or request a user-approved budget change."],
                    owner="user",
                )
            )
        plans = {
            name: build_repair_plan(
                self.design, self.contract, self.config, self.templates, template_name=name
            )
            for name in names
        }
        run_id = next(iter(plans.values())).run_id
        if len({plan.run_id for plan in plans.values()}) != 1:
            raise ValueError("All trials must share one run_id")
        estimate = ResourceEstimator(self.config).validate_total(names, parallel=parallel)
        run_dir = self.output_root / run_id
        self._write_resolved_inputs(run_dir)
        self._write_json(run_dir / "run_request.json", {
            "template_names": names,
            "parallel": parallel,
            "dynamic_supplement": self.config.planner.enable_dynamic_supplement,
            "warm_start": initial_warm_start.summary().model_dump(mode="json") if initial_warm_start else None,
            "synthetic": True,
        })
        artifact_store = LocalArtifactStore(run_dir / "artifacts")
        baseline_ref = artifact_store.put_json(
            "baseline",
            "baseline",
            self.design.model_dump(mode="json"),
            protected=True,
        )
        journal_store = JournalStore(run_dir)
        journal = journal_store.load_or_create(run_id, next(iter(plans.values())).config_hash)
        if not resume and (run_dir / "summary.json").exists() and journal.status in {"SUCCEEDED", "NO_CLEAN_INCUMBENT"}:
            return self._load_completed(run_dir)
        lock = RunLock(run_dir, run_id)
        if resume and not lock.reconcile_stale():
            raise StateTransitionError(
                diagnostic(
                    "PACT-STATE-023",
                    "Run lock belongs to an active process or another run.",
                    run_id=run_id,
                    owner="platform",
                )
            )
        lock.acquire()
        logger = EventLogger(run_id, run_dir / "events.jsonl")
        if resume:
            logger.load()
        logger.emit("run_started", {"backend": self.config.run.execution_backend, "resume": resume, "parallel": parallel})
        executions: list[TrialExecution] = []
        first_error: Exception | None = None
        portfolio = PortfolioScheduler(
            self.config,
            names,
            parallel=parallel,
            safe_mode=resume or journal.safe_mode,
            default_portfolio=default_portfolio,
        )
        resources = ResourceScheduler(run_id, run_dir, self.config, parallel=parallel)
        plan_only = self.config.resources.profile == "plan_only"
        peak_parallel = 0
        resource_rejections = 0
        try:
            journal.status = "RUNNING"
            journal.recovery_required = False
            journal.safe_mode = resume or journal.safe_mode
            journal_store.save(journal)
            try:
                resources.reserve_shared()
            except ResourceError as error:
                if (
                    error.diagnostic.error_code == "PACT-RESOURCE-002"
                    and self.config.resources.on_exhausted == "PLAN_ONLY_FALLBACK"
                ):
                    plan_only = True
                    portfolio.dynamic_enabled = False
                    resources.degradation_count += 1
                    logger.emit("resource_degraded", {
                        "mode": "plan_only",
                        "reason": error.diagnostic.summary,
                        "implementation_started": False,
                    })
                else:
                    raise
            while True:
                incumbent = IncumbentSelector().select(
                    [(execution.record, execution.signoff) for execution in executions if execution.signoff],
                    self.contract,
                )
                batch_names = portfolio.next_batch(
                    has_incumbent=incumbent is not None,
                    consumed=len(executions),
                )
                if not batch_names:
                    break
                for name in batch_names:
                    if name not in plans:
                        plans[name] = build_repair_plan(
                            self.design, self.contract, self.config, self.templates, template_name=name
                        )
                batch_plans = [plans[name] for name in batch_names]
                try:
                    resources.check_new_batch(
                        [plan.config_source for plan in batch_plans],
                        [execution.plan.config_source for execution in executions],
                        additional_trials=len(batch_plans),
                    )
                except ResourceError as error:
                    resource_rejections += 1
                    logger.emit("resource_exhausted", {
                        "diagnostic": error.diagnostic.model_dump(mode="json"),
                        "new_trials_started": False,
                    })
                    portfolio._skip_pending(error.diagnostic.summary)
                    if not executions:
                        raise
                    break
                runners = [
                    MockTrialRunner(
                        design=self.design,
                        contract=self.contract,
                        config=self.config,
                        plan=plan,
                        truth=self.truth,
                        run_dir=run_dir,
                        baseline_ref=baseline_ref,
                        journal_store=journal_store,
                        journal=journal,
                        resource_scheduler=resources,
                        orchestrator_factory=self.orchestrator_factory,
                        templates=self.templates,
                        incumbent=incumbent,
                        safe_mode=resume or journal.safe_mode,
                    )
                    for plan in batch_plans
                ]
                if parallel and len(runners) > 1:
                    with ThreadPoolExecutor(max_workers=min(portfolio.slots, len(runners))) as pool:
                        batch = list(pool.map(lambda runner: runner.execute(resume=resume, plan_only=plan_only), runners))
                else:
                    batch = [runner.execute(resume=resume, plan_only=plan_only) for runner in runners]
                for execution, name in zip(batch, batch_names):
                    execution.dynamic = name not in names
                executions.extend(batch)
                peak_parallel = max(peak_parallel, len(batch) if parallel else 1)
                for execution in batch:
                    logger.extend(execution.events)
                if any(execution.error for execution in batch):
                    break
            executions.sort(key=lambda execution: execution.record.trial_id)
            incumbent = IncumbentSelector().select(
                [(execution.record, execution.signoff) for execution in executions if execution.signoff],
                self.contract,
            )
            rollback_manager = RollbackManager()
            for execution in executions:
                if (
                    execution.record.status == TrialStatus.ACCEPTED
                    and (incumbent is None or execution.record.trial_id != incumbent.trial_id)
                ):
                    report = rollback_manager.rollback(execution.record, "Non-incumbent accepted trial")
                    logger.emit("rollback", report.model_dump(mode="json"), trial_id=execution.record.trial_id)
                    MockTrialRunner._write_model(
                        run_dir / "trials" / execution.record.trial_id / "trial_record.json", execution.record
                    )
            first_error = next((execution.error for execution in executions if execution.error), None)
            resources.release_all()
            summary = self._summary(
                run_id,
                next(iter(plans.values())).config_hash,
                baseline_ref,
                executions,
                incumbent,
                parallel,
                portfolio=portfolio,
                resources=resources,
                estimate=estimate,
                plan_only=plan_only,
                peak_parallel=peak_parallel,
                resource_rejections=resource_rejections,
            )
            metrics = build_run_metrics(summary, executions)
            self._write_json(run_dir / "summary.json", summary.model_dump(mode="json"))
            self._write_json(run_dir / "metrics.json", metrics.model_dump(mode="json"))
            self._write_json(run_dir / "leases.json", {
                "leases": resources.leases.snapshot(),
                "reconciliation": resources.leases.reconcile(),
                "synthetic": True,
            })
            if incumbent:
                self._write_json(run_dir / "incumbent.json", incumbent.model_dump(mode="json"))
            if portfolio.stop_reason:
                logger.emit("portfolio_stopped", {
                    "reason": portfolio.stop_reason,
                    "skipped_templates": portfolio.skipped,
                })
            logger.emit("run_finished", {"status": summary.status, "accepted_trial_id": incumbent.trial_id if incumbent else None})
            logger.save()
            if first_error:
                status = "CRASHED" if isinstance(first_error, SimulatedCrashError) else "FAILED"
                journal_store.mark(journal, status, recovery_required=isinstance(first_error, SimulatedCrashError))
            else:
                journal_store.mark(journal, "SUCCEEDED" if incumbent else "NO_CLEAN_INCUMBENT")
            result = RunExecution(run_dir, summary, metrics, executions, incumbent)
        except Exception:
            logger.save()
            journal_store.mark(journal, "FAILED", recovery_required=True)
            raise
        finally:
            resources.release_all()
            lock.release()
        if self.config.history.enabled and self.config.history.auto_record:
            residual_records = [
                record
                for execution in executions
                for record in records_from_execution(execution, self.design, self.contract, self.config)
            ]
            if residual_records:
                open_trial_store(self.config).append(residual_records)
        if first_error:
            raise first_error
        return result

    def _summary(
        self,
        run_id,
        config_hash,
        baseline_ref,
        executions,
        incumbent,
        parallel,
        *,
        portfolio: PortfolioScheduler,
        resources: ResourceScheduler,
        estimate: ResourceEstimate,
        plan_only: bool,
        peak_parallel: int,
        resource_rejections: int,
    ) -> RunSummary:
        usages = [execution.receipt.actual_usage if execution.receipt else {} for execution in executions]
        queue = [execution.queue_minutes for execution in executions]
        cpu = sum(usage.get("cpu_hours", usage.get("stages_completed", 0.0) * 0.01) for usage in usages)
        durations = [
            usage.get("wall_minutes", usage.get("stages_completed", 0.0) * 0.1) + queued
            for usage, queued in zip(usages, queue)
        ]
        saved_compute = sum(usage.get("saved_compute_cpu_hours", 0.0) for usage in usages)
        wall = max(durations) if parallel and durations else sum(durations)
        orphan_count = 0
        for execution in executions:
            if execution.implementation:
                orphan_count += len(execution.implementation.active_job_ids)
            if execution.orchestrator:
                orphan_count += len(execution.orchestrator.active_job_ids)
        if any(execution.error for execution in executions):
            status = "FAILED"
        elif plan_only:
            status = "PLAN_ONLY"
        else:
            status = "SUCCEEDED" if incumbent else "NO_CLEAN_INCUMBENT"
        return RunSummary(
            run_id=run_id,
            seed=self.config.run.seed,
            config_hash=config_hash,
            execution_backend=self.config.run.execution_backend,
            status=status,
            trial_ids=[execution.record.trial_id for execution in executions],
            accepted_trial_id=incumbent.trial_id if incumbent else None,
            planned_trial_count=len(portfolio.requested),
            dynamic_trials_consumed=sum(
                execution.dynamic and execution.record.status != TrialStatus.ABSTAINED
                for execution in executions
            ),
            skipped_trial_count=len(portfolio.skipped),
            total_trials_consumed=sum(execution.record.status != TrialStatus.ABSTAINED for execution in executions),
            total_cpu_hours=cpu,
            wall_minutes=wall,
            saved_compute_cpu_hours=saved_compute,
            eco_flow_count=sum(execution.signoff.side_effects.eco_flow_count for execution in executions if execution.signoff),
            rollback_count=sum(execution.record.rollback_complete for execution in executions),
            orphan_job_count=orphan_count,
            real_license_count=0,
            peak_parallel_trials=peak_parallel,
            peak_machine_count=1 if executions and not plan_only else 0,
            active_lease_count=resources.leases.active_lease_count,
            expired_lease_count=resources.leases.expired_lease_count,
            resource_rejection_count=resource_rejections + resources.disk.rejection_count,
            degradation_count=resources.degradation_count,
            queue_minutes=sum(queue),
            disk_usage_gb=resources.disk.usage_bytes() / (1024 ** 3),
            estimated_cpu_hours=estimate.estimated_cpu_hours + estimate.rescue_cpu_hours,
            estimated_wall_minutes=estimate.estimated_wall_minutes + estimate.estimated_queue_minutes,
            estimated_disk_gb=estimate.estimated_disk_gb + estimate.rescue_disk_gb,
            stop_reason=portfolio.stop_reason,
            baseline_artifact_hash=baseline_ref.hash,
            synthetic=True,
        )

    def _write_resolved_inputs(self, run_dir: Path) -> None:
        run_dir.mkdir(parents=True, exist_ok=True)
        dump_yaml(run_dir / "manifest.resolved.yaml", self.design.model_dump(mode="json"))
        dump_yaml(run_dir / "contract.resolved.yaml", self.contract.model_dump(mode="json"))
        dump_yaml(run_dir / "config.resolved.yaml", self.config.model_dump(mode="json"))
        self._write_json(run_dir / "private" / "mock_truth.json", {
            "synthetic": True,
            "truth": self.truth.model_dump(mode="json"),
        })

    def _load_completed(self, run_dir: Path) -> RunExecution:
        summary = RunSummary.model_validate_json((run_dir / "summary.json").read_text(encoding="utf-8"))
        metrics = RunMetrics.model_validate_json((run_dir / "metrics.json").read_text(encoding="utf-8"))
        executions = []
        for trial_id in summary.trial_ids:
            trial_dir = run_dir / "trials" / trial_id
            record = TrialRecord.model_validate_json((trial_dir / "trial_record.json").read_text(encoding="utf-8"))
            plan = RepairPlan.model_validate_json((run_dir / "plans" / f"{record.plan_id}.json").read_text(encoding="utf-8"))
            signoff = SignoffResult.model_validate_json((trial_dir / "signoff.json").read_text(encoding="utf-8")) if record.signoff_ref else None
            receipt = ExecutionReceipt.model_validate_json((trial_dir / "execution_receipt.json").read_text(encoding="utf-8")) if (trial_dir / "execution_receipt.json").exists() else None
            executions.append(TrialExecution(plan, record, signoff, receipt))
        incumbent = None
        if (run_dir / "incumbent.json").exists():
            incumbent = IncumbentSelection.model_validate_json((run_dir / "incumbent.json").read_text(encoding="utf-8"))
        return RunExecution(run_dir, summary, metrics, executions, incumbent)

    @staticmethod
    def _write_json(path: Path, value: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        with temporary.open("w", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
