"""EDA adapter protocols. No commercial tool implementation is implied."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from pact_eco.models.action import ChangeSet, ECOAction
from pact_eco.models.manifest import DesignManifest, HealthReport
from pact_eco.models.qor import CheckpointObservation, PlanEvaluation, PreflightReport, SignoffResult
from pact_eco.models.risk import RiskGate, RiskReport
from pact_eco.models.trial import PhysicalPolicy, RepairPlan, TrialConfig

if TYPE_CHECKING:
    from pact_eco.adapters.mock_implementation import ImplementationDB
    from pact_eco.models.contract import QoRContract
    from pact_eco.models.orchestration import FlowObservation


class PTDMSAAdapter(Protocol):
    def discover_capabilities(self, manifest: DesignManifest) -> dict: ...

    def validate_baseline(self, manifest: DesignManifest) -> HealthReport: ...

    def extract_baseline_features(self, manifest: DesignManifest) -> dict: ...

    def generate_candidates(self, config: TrialConfig, priors: dict | None = None) -> list[ECOAction]: ...

    def evaluate_candidate(self, action: ECOAction, fidelity: str) -> PlanEvaluation: ...

    def evaluate_combined_plan(self, plan: RepairPlan, fidelity: str) -> PlanEvaluation: ...

    def export_change_set(self, plan: RepairPlan) -> ChangeSet: ...


class ImplementationAdapter(Protocol):
    def preflight(self, change_set: ChangeSet, policy: PhysicalPolicy) -> PreflightReport: ...

    def apply(self, change_set: ChangeSet, checkpoint: str) -> str: ...

    def legalize(self, job_id: str) -> str: ...

    def route(self, job_id: str) -> str: ...

    def extract(self, job_id: str) -> str: ...

    def observe_qor(self, job_id: str, checkpoint: str) -> CheckpointObservation: ...

    def get_action_fidelity(self, job_id: str) -> list[ECOAction]: ...

    def get_db(self, job_id: str) -> ImplementationDB: ...

    def restore(self, change_set: ChangeSet, checkpoint: str) -> str: ...

    def stop(self, job_id: str, reason: str) -> None: ...


class RiskAdapter(Protocol):
    def evaluate(
        self,
        *,
        trial_id: str,
        gate: RiskGate,
        attempt: int,
        design: DesignManifest,
        change_set: ChangeSet,
        evaluation: PlanEvaluation,
        observation: FlowObservation | None = None,
    ) -> RiskReport: ...


class SignoffAdapter(Protocol):
    def run_full_signoff(self, implementation_db: ImplementationDB, contract: QoRContract) -> SignoffResult: ...
