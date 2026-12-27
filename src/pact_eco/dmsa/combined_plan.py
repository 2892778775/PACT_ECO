"""L1/L2 combined-plan prediction with deterministic interaction penalties."""

from __future__ import annotations

from itertools import combinations

from pydantic import ValidationError

from pact_eco.dmsa.lookahead import classify_lookahead
from pact_eco.models.action import ECOAction, PredictionInterval
from pact_eco.models.config import RunConfig
from pact_eco.models.contract import QoRContract
from pact_eco.models.manifest import DesignManifest, ScenarioSlacks
from pact_eco.models.qor import PlanEvaluation, QoRSideEffects, TimingMetrics
from pact_eco.models.trial import TrialConfig
from pact_eco.utils.ids import stable_id


class CombinedPlanEvaluator:
    """Uses only baseline and predictions; hidden Mock truth is not accepted here."""

    def __init__(self, design: DesignManifest, contract: QoRContract, config: RunConfig) -> None:
        self.design = design
        self.contract = contract
        self.config = config
        self.trial_config: TrialConfig | None = None

    def evaluate(
        self,
        actions: list[ECOAction],
        plan_id: str,
        fidelity: str,
        *,
        evaluation_id: str | None = None,
    ) -> PlanEvaluation:
        if fidelity not in {"L1", "L2"}:
            raise ValueError("fidelity must be L1 or L2")
        actions = sorted(actions, key=lambda action: action.action_id)
        predicted: dict[str, dict[str, ScenarioSlacks]] = {}
        for endpoint in self.design.endpoints:
            predicted[endpoint.endpoint_id] = {
                scenario: ScenarioSlacks(
                    setup=slack.setup,
                    hold=slack.hold,
                )
                for scenario, slack in endpoint.scenario_slacks.items()
            }

        interaction_penalty = 0.0
        if fidelity == "L2":
            interaction_penalty = self._apply_combined_effects(actions, predicted)
        else:
            self._apply_independent_effects(actions, predicted)

        side_effects = self._side_effects(actions)
        timing = self._timing(predicted)
        lookahead = classify_lookahead(
            self.design,
            {
                endpoint: {
                    scenario: slacks.model_dump() for scenario, slacks in scenario_values.items()
                }
                for endpoint, scenario_values in predicted.items()
            },
            setup_margin_ps=self.contract.hard_constraints.setup.margin_ps,
            hold_margin_ps=self.contract.hard_constraints.hold.margin_ps,
            near_critical_margin_ps=self.config.planner.near_critical_margin_ps,
            lookahead_margin_ps=self.config.planner.lookahead_margin_ps,
            fidelity=fidelity,
        )
        hard_violations = self._hard_violations(timing, side_effects)
        soft_violations = self._soft_violations(timing, side_effects)
        interval = self._prediction_interval(actions)
        release = ["baseline_reports", f"{fidelity}_predictions"]
        if fidelity == "L2":
            release.extend(["combined_interaction", "shadow_V1", "lookahead_V2"])
        return PlanEvaluation(
            evaluation_id=evaluation_id
            or stable_id("eval", plan_id, fidelity, [action.action_id for action in actions]),
            plan_id=plan_id,
            fidelity=fidelity,
            predicted_slacks=predicted,
            timing=timing,
            side_effects=side_effects,
            total_interaction_penalty_ps=interaction_penalty,
            prediction_interval=interval,
            lookahead=lookahead,
            hard_constraint_violations=hard_violations,
            soft_budget_violations=soft_violations,
            passed=not hard_violations,
            information_release=release,
        )

    def _apply_independent_effects(
        self, actions: list[ECOAction], predicted: dict[str, dict[str, ScenarioSlacks]]
    ) -> None:
        for action in actions:
            for endpoint_id in action.target_endpoints:
                for scenario, effects in action.predicted_effects.items():
                    slack = predicted[endpoint_id][scenario]
                    slack.setup += effects.get("setup", 0.0)
                    slack.hold += effects.get("hold", 0.0)

    def _apply_combined_effects(
        self, actions: list[ECOAction], predicted: dict[str, dict[str, ScenarioSlacks]]
    ) -> float:
        total_penalty = 0.0
        by_group: dict[str, list[ECOAction]] = {}
        for action in actions:
            by_group.setdefault(action.target_group, []).append(action)
        for group, group_actions in sorted(by_group.items()):
            endpoints = [endpoint for endpoint in self.design.endpoints if endpoint.shared_group == group]
            for scenario in self.design.active_scenarios:
                for check in ("setup", "hold"):
                    effects = [action.predicted_effects[scenario].get(check, 0.0) for action in group_actions]
                    combined = sum(effects)
                    for first, second in combinations(group_actions, 2):
                        first_effect = first.predicted_effects[scenario].get(check, 0.0)
                        second_effect = second.predicted_effects[scenario].get(check, 0.0)
                        if first_effect > 0.0 and second_effect > 0.0:
                            penalty = self.config.planner.interaction_penalty_ratio * min(
                                first_effect, second_effect
                            )
                            combined -= penalty
                            total_penalty += penalty
                    for endpoint in endpoints:
                        slack = predicted[endpoint.endpoint_id][scenario]
                        setattr(slack, check, getattr(slack, check) + combined)
        return total_penalty

    def _timing(
        self, predicted: dict[str, dict[str, ScenarioSlacks]]
    ) -> dict[str, dict[str, TimingMetrics]]:
        result: dict[str, dict[str, TimingMetrics]] = {}
        for scenario in self.design.active_scenarios:
            result[scenario] = {}
            for check in ("setup", "hold"):
                margin = getattr(self.contract.hard_constraints, check).margin_ps
                result[scenario][check] = TimingMetrics.from_slacks(
                    [getattr(predicted[endpoint][scenario], check) for endpoint in predicted],
                    margin,
                )
        return result

    def _side_effects(self, actions: list[ECOAction]) -> QoRSideEffects:
        new_drc = sum(
            1
            for action in actions
            if action.action_type.value == "buffer_insertion" and action.physical_risk >= 0.85
        )
        return QoRSideEffects(
            area_increase_pct=sum(action.predicted_costs.area_increase_pct for action in actions),
            total_power_increase_pct=sum(action.predicted_costs.total_power_increase_pct for action in actions),
            leakage_power_increase_pct=sum(action.predicted_costs.leakage_power_increase_pct for action in actions),
            dynamic_power_increase_pct=sum(action.predicted_costs.dynamic_power_increase_pct for action in actions),
            buffer_count=sum(action.predicted_costs.buffer_count for action in actions),
            displacement_um=sum(action.predicted_costs.displacement_um for action in actions),
            new_drc_violations=new_drc,
            eco_flow_count=1 if actions else 0,
        )

    def _hard_violations(
        self,
        timing: dict[str, dict[str, TimingMetrics]],
        side_effects: QoRSideEffects,
    ) -> list[str]:
        violations: list[str] = []
        for scenario in self.design.active_scenarios:
            for check in ("setup", "hold"):
                constraint = getattr(self.contract.hard_constraints, check)
                metrics = timing[scenario][check]
                if metrics.wns_ps < 0.0:
                    violations.append(f"{scenario}/{check}: WNS {metrics.wns_ps:.3f} ps below margin")
                if metrics.tns_ps < constraint.tns_target_ps:
                    violations.append(f"{scenario}/{check}: TNS target missed")
                if metrics.nvp > constraint.nvp_target:
                    violations.append(f"{scenario}/{check}: NVP target missed")
        hard = self.contract.hard_constraints
        if side_effects.new_drc_violations > hard.new_drc_violations_max:
            violations.append("new DRC violations exceed hard contract")
        if side_effects.area_increase_pct > hard.area_increase_pct_max:
            violations.append("area increase exceeds hard contract")
        if side_effects.total_power_increase_pct > hard.total_power_increase_pct_max:
            violations.append("total power increase exceeds hard contract")
        if side_effects.leakage_power_increase_pct > hard.leakage_power_increase_pct_max:
            violations.append("leakage power increase exceeds hard contract")
        return violations

    def _soft_violations(
        self,
        timing: dict[str, dict[str, TimingMetrics]],
        side_effects: QoRSideEffects,
    ) -> list[str]:
        violations: list[str] = []
        budgets = self.trial_config.budgets if self.trial_config else None
        buffer_limit = budgets.buffer_count if budgets else self.config.repair.max_buffer_actions
        displacement_limit = budgets.displacement_um if budgets else self.config.repair.max_displacement_um
        if side_effects.buffer_count > buffer_limit:
            violations.append("local buffer soft budget exceeded")
        if side_effects.displacement_um > displacement_limit:
            violations.append("local displacement soft budget exceeded")
        if budgets:
            if side_effects.area_increase_pct > budgets.area_increase_pct:
                violations.append("local area soft budget exceeded")
            if side_effects.total_power_increase_pct > budgets.total_power_increase_pct:
                violations.append("local total power soft budget exceeded")
        if self.trial_config:
            for check in ("setup", "hold"):
                target = getattr(self.trial_config.targets, f"{check}_margin_ps")
                worst = min(metrics.wns_ps + self.contract.hard_constraints.__getattribute__(check).margin_ps for checks in timing.values() for name, metrics in checks.items() if name == check)
                if worst < target:
                    violations.append(f"local {check} target missed")
        return sorted(set(violations))

    @staticmethod
    def _prediction_interval(actions: list[ECOAction]) -> PredictionInterval:
        if not actions:
            return PredictionInterval(lower_ps=0.0, upper_ps=0.0)
        return PredictionInterval(
            lower_ps=min(action.prediction_interval.lower_ps for action in actions),
            upper_ps=max(action.prediction_interval.upper_ps for action in actions),
        )
