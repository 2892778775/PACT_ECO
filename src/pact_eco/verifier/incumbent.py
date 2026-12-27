"""Deterministic incumbent selection using only ordered contract objectives."""

from __future__ import annotations

from pact_eco.models.base import SchemaModel
from pact_eco.models.contract import QoRContract
from pact_eco.models.qor import SignoffResult
from pact_eco.models.trial import TrialRecord, Verdict


class IncumbentSelection(SchemaModel):
    run_id: str
    trial_id: str
    plan_id: str
    signoff_id: str
    verdict: Verdict
    ordered_objective_values: dict[str, float]
    synthetic: bool = True


class IncumbentSelector:
    def select(
        self,
        candidates: list[tuple[TrialRecord, SignoffResult]],
        contract: QoRContract,
    ) -> IncumbentSelection | None:
        accepted = [
            (record, signoff)
            for record, signoff in candidates
            if record.verdict and record.verdict.verdict == "ACCEPT"
        ]
        if not accepted:
            return None
        ranked = sorted(
            accepted,
            key=lambda item: self._rank(item[0], item[1], contract),
        )
        record, signoff = ranked[0]
        return IncumbentSelection(
            run_id=record.run_id,
            trial_id=record.trial_id,
            plan_id=record.plan_id or signoff.trial_id,
            signoff_id=signoff.signoff_id,
            verdict=record.verdict,
            ordered_objective_values=self._objective_values(signoff),
        )

    def _rank(self, record: TrialRecord, signoff: SignoffResult, contract: QoRContract) -> tuple:
        values = self._objective_values(signoff)
        rank: list[float | str] = []
        for objective in contract.selection_policy.ordered_objectives:
            if objective == "hard_constraints_satisfied":
                rank.append(0.0)
            elif objective.startswith("higher_"):
                rank.append(-values[objective])
            elif objective.startswith("lower_"):
                rank.append(values[objective])
            else:
                raise ValueError(f"Unsupported selection objective: {objective}")
        rank.append(record.trial_id)
        return tuple(rank)

    @staticmethod
    def _objective_values(signoff: SignoffResult) -> dict[str, float]:
        setup = min(metrics.wns_ps for checks in signoff.timing.values() for name, metrics in checks.items() if name == "setup")
        hold = min(metrics.wns_ps for checks in signoff.timing.values() for name, metrics in checks.items() if name == "hold")
        side = signoff.side_effects
        return {
            "higher_min_setup_margin": setup,
            "higher_min_hold_margin": hold,
            "lower_total_power_increase": side.total_power_increase_pct,
            "lower_area_increase": side.area_increase_pct,
            "lower_physical_disruption": side.displacement_um,
            "lower_eco_flow_count": float(side.eco_flow_count),
        }
