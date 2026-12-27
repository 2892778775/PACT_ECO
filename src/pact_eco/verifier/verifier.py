"""Independent clean verification. Only this component may authorize ACCEPTED."""

from __future__ import annotations

from pact_eco.models.action import ECOAction, ExecutionStatus
from pact_eco.models.contract import QoRContract
from pact_eco.models.manifest import DesignManifest
from pact_eco.models.qor import SignoffResult, TimingMetrics
from pact_eco.models.trial import TrialRecord, TrialStatus, Verdict
from pact_eco.verifier.common import metric_definitions_hash, scenario_set_hash


class IndependentVerifier:
    version = "independent-verifier-1.0.0"

    def verify(
        self,
        design: DesignManifest,
        contract: QoRContract,
        signoff: SignoffResult,
        actions: list[ECOAction],
    ) -> Verdict:
        reasons: list[str] = []
        if contract.hard_constraints.final_signoff_required and not signoff.complete:
            reasons.append("final signoff is incomplete")
        if not signoff.tool_provenance or not {
            "adapter", "tool", "version", "implementation_job"
        }.issubset(signoff.tool_provenance):
            reasons.append("tool provenance is incomplete")
        if signoff.scenario_set_hash != scenario_set_hash(design):
            reasons.append("scenario set hash does not match active design scenarios")
        if signoff.metric_definitions_hash != metric_definitions_hash(contract):
            reasons.append("metric definitions hash does not match QoRContract")
        expected_scenarios = set(design.active_scenarios)
        coverage_valid = set(signoff.predicted_slacks) == {
            endpoint.endpoint_id for endpoint in design.endpoints
        } and all(
            set(scenario_values) == expected_scenarios
            for scenario_values in signoff.predicted_slacks.values()
        )
        if not coverage_valid:
            reasons.append("signoff endpoint/scenario coverage is incomplete")
        if coverage_valid:
            for scenario in design.active_scenarios:
                for check in ("setup", "hold"):
                    constraint = getattr(contract.hard_constraints, check)
                    slacks = [
                        getattr(signoff.predicted_slacks[endpoint.endpoint_id][scenario], check)
                        for endpoint in design.endpoints
                    ]
                    metrics = TimingMetrics.from_slacks(slacks, constraint.margin_ps)
                    if metrics.wns_ps < 0.0:
                        reasons.append(f"{scenario}/{check}: signoff WNS {metrics.wns_ps:.3f} ps")
                    if metrics.tns_ps < constraint.tns_target_ps:
                        reasons.append(f"{scenario}/{check}: signoff TNS target missed")
                    if metrics.nvp > constraint.nvp_target:
                        reasons.append(f"{scenario}/{check}: signoff NVP target missed")
                    if signoff.timing.get(scenario, {}).get(check) != metrics:
                        reasons.append(f"{scenario}/{check}: reported timing is not independently reproducible")
        side = signoff.side_effects
        hard = contract.hard_constraints
        if side.new_drc_violations > hard.new_drc_violations_max:
            reasons.append("new DRC violations exceed hard contract")
        if side.area_increase_pct > hard.area_increase_pct_max:
            reasons.append("area increase exceeds hard contract")
        if side.total_power_increase_pct > hard.total_power_increase_pct_max:
            reasons.append("total power increase exceeds hard contract")
        if side.leakage_power_increase_pct > hard.leakage_power_increase_pct_max:
            reasons.append("leakage power increase exceeds hard contract")
        unresolved = [action for action in actions if action.execution_status in {
            ExecutionStatus.PENDING,
            ExecutionStatus.PARTIALLY_APPLIED,
            ExecutionStatus.FAILED,
        }]
        if len(unresolved) > hard.unresolved_eco_actions_max:
            reasons.append("change set contains unresolved or failed ECO actions")
        for action in actions:
            if action.execution_status == ExecutionStatus.APPLIED_WITH_SUBSTITUTION and not action.actual_execution_fields.get(
                "contract_compliant", False
            ):
                reasons.append(f"unapproved cell substitution: {action.action_id}")
        reasons = sorted(set(reasons))
        return Verdict(
            verdict="REJECT" if reasons else "ACCEPT",
            trial_id=signoff.trial_id,
            signoff_ref=signoff.signoff_id,
            reasons=reasons or ["All signoff, hard-contract, provenance, and fidelity checks passed."],
            contract_hash=contract.content_hash,
            verifier_version=self.version,
            synthetic=signoff.synthetic,
        )

    def apply_verdict(
        self,
        record: TrialRecord,
        design: DesignManifest,
        contract: QoRContract,
        signoff: SignoffResult,
    ) -> Verdict:
        verdict = self.verify(design, contract, signoff, record.actual_actions)
        record.signoff_ref = signoff.signoff_id
        if verdict.verdict == "ACCEPT":
            record.transition_to(TrialStatus.ACCEPTED, verifier_authorized=True)
            record.verdict = verdict
        else:
            record.verdict = verdict
            record.transition_to(TrialStatus.REJECTED)
        return verdict
