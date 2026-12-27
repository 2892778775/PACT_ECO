"""Deterministic root-cause candidate generation and risk scoring."""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import groupby

from pact_eco.models.action import (
    ActionTemplate,
    ActionType,
    ECOAction,
    PredictionInterval,
)
from pact_eco.models.config import RunConfig
from pact_eco.models.contract import QoRContract
from pact_eco.models.manifest import DesignManifest, Endpoint, RootCause
from pact_eco.models.trial import TrialConfig
from pact_eco.utils.ids import stable_id


@dataclass
class CandidateBatch:
    actions: list[ECOAction] = field(default_factory=list)
    abstain_reasons: list[str] = field(default_factory=list)
    root_causes: dict[str, str] = field(default_factory=dict)


class CandidateGenerator:
    def __init__(
        self,
        design: DesignManifest,
        contract: QoRContract,
        config: RunConfig,
        templates: list[ActionTemplate],
        plan_id: str,
    ) -> None:
        self.design = design
        self.contract = contract
        self.config = config
        self.templates = templates
        self.plan_id = plan_id
        self.trial_config: TrialConfig | None = None
        self.warm_start = None
        self.excluded_regions = set(design.excluded_regions).union(config.repair.excluded_regions)

    def generate(self) -> CandidateBatch:
        batch = CandidateBatch()
        endpoints = sorted(self.design.endpoints, key=lambda item: (item.shared_group, item.endpoint_id))
        for group, grouped in groupby(endpoints, key=lambda item: item.shared_group):
            members = list(grouped)
            if any(endpoint.region in self.excluded_regions for endpoint in members):
                batch.abstain_reasons.append(f"{group}: excluded by user region policy")
                continue
            setup_violations = [
                endpoint for endpoint in members
                if any(slack.setup < self.contract.hard_constraints.setup.margin_ps
                       for slack in endpoint.scenario_slacks.values())
            ]
            hold_violations = [
                endpoint for endpoint in members
                if any(slack.hold < self.contract.hard_constraints.hold.margin_ps
                       for slack in endpoint.scenario_slacks.values())
            ]
            if not setup_violations and not hold_violations:
                continue
            representative = self._worst_endpoint(setup_violations or hold_violations, "setup" if setup_violations else "hold")
            batch.root_causes[group] = representative.root_cause.dominant
            if (
                representative.root_cause.clock_skew > self.design.clock_skew_abstain_threshold
                and representative.root_cause.dominant == "clock_skew"
            ):
                batch.abstain_reasons.append(
                    f"{group}: clock_skew dominates; escalate instead of adding data-path buffers"
                )
                continue
            if setup_violations:
                if not self.design.capabilities.fix_eco_timing:
                    batch.abstain_reasons.append(f"{group}: missing capability fix_eco_timing")
                else:
                    self._add_setup_candidates(batch, members, representative.root_cause)
            if hold_violations:
                if not self.design.capabilities.fix_eco_timing:
                    batch.abstain_reasons.append(f"{group}: missing capability fix_eco_timing")
                else:
                    self._add_candidates_for(
                        batch, members, "hold",
                        [ActionType.DELAY_INSERTION, ActionType.SLOW_CELL],
                    )
        batch.actions.sort(key=lambda action: action.action_id)
        batch.abstain_reasons.sort()
        return batch

    def _add_setup_candidates(
        self, batch: CandidateBatch, members: list[Endpoint], root_cause: RootCause
    ) -> None:
        dominant = root_cause.dominant
        if dominant == "cell_delay":
            action_types = [ActionType.VT_SWAP, ActionType.SIZING]
        elif dominant in {"net_delay", "input_slew", "si_delta"}:
            action_types = [ActionType.BUFFER_INSERTION, ActionType.SIZING]
        else:
            action_types = [ActionType.VT_SWAP, ActionType.SIZING]
        self._add_candidates_for(batch, members, "setup", action_types)

    def _add_candidates_for(
        self,
        batch: CandidateBatch,
        members: list[Endpoint],
        target_check: str,
        action_types: list[ActionType],
    ) -> None:
        allowed = set(self.config.repair.allowed_methods)
        if self.trial_config is not None:
            allowed = {ActionType(method) for method in self.trial_config.allowed_methods}
        for action_type in action_types:
            if action_type not in allowed:
                batch.abstain_reasons.append(
                    f"{members[0].shared_group}: {action_type.value} excluded by user action whitelist"
                )
                continue
            template = next((item for item in self.templates if item.action_type == action_type), None)
            if template is None:
                batch.abstain_reasons.append(
                    f"{members[0].shared_group}: missing template for {action_type.value}"
                )
                continue
            if not template.old_new_cell_compatible:
                continue
            action = self._make_action(template, members, target_check)
            if self.warm_start is not None and self.warm_start.action_masked(action):
                batch.abstain_reasons.append(
                    f"{members[0].shared_group}: {action_type.value} excluded by approved EngineerOverride"
                )
                continue
            unsafe_reason = self._unsafe_side_effect(action, members, target_check)
            if unsafe_reason:
                batch.abstain_reasons.append(unsafe_reason)
                continue
            batch.actions.append(action)

    def _make_action(
        self, template: ActionTemplate, members: list[Endpoint], target_check: str
    ) -> ECOAction:
        group = members[0].shared_group
        scenario_effects = {
            scenario: template.effects_for(scenario) for scenario in self.design.active_scenarios
        }
        physical = max(endpoint.physical.displacement_risk for endpoint in members)
        physical_risk = min(1.0, template.physical_risk + 0.5 * physical)
        uncertainty = template.prediction_uncertainty_ps * (1.0 + physical)
        central = sum(effect.get(target_check, 0.0) for effect in scenario_effects.values()) / len(scenario_effects)
        action_id = stable_id(
            "act", self.plan_id, group, target_check, template.template_id, template.template_version
        )
        action = ECOAction(
            action_id=action_id,
            plan_id=self.plan_id,
            action_type=template.action_type,
            target_check=target_check,
            target_group=group,
            target_endpoints=[endpoint.endpoint_id for endpoint in members],
            region=members[0].region,
            template_id=template.template_id,
            template_version=template.template_version,
            predicted_effects=scenario_effects,
            predicted_costs=template.costs,
            physical_risk=physical_risk,
            uncertainty_ps=uncertainty,
            implementation_failure_prior=template.implementation_failure_prior,
            prediction_interval=PredictionInterval(
                lower_ps=central - uncertainty, upper_ps=central + uncertainty
            ),
            selection_reason=f"{target_check} repair for {group}; root-cause template {template.template_id}",
        )
        if self.warm_start is not None:
            estimates = []
            for scenario in self.design.active_scenarios:
                estimate = self.warm_start.margin_for(action=action, scenario=scenario, check=target_check)
                estimates.append(estimate)
                action.predicted_effects[scenario][target_check] -= estimate.margin_ps
            interval_scale = max(estimate.interval_scale for estimate in estimates)
            action.uncertainty_ps *= interval_scale
            action.prediction_interval = PredictionInterval(
                lower_ps=central - action.uncertainty_ps,
                upper_ps=central + action.uncertainty_ps,
            )
            action.selection_reason += (
                f"; warm-start source={estimates[0].source}, "
                f"confidence={max(item.confidence for item in estimates):.3f}"
            )
        action.score = self._score(action)
        return action

    def _score(self, action: ECOAction) -> float:
        planner = self.config.planner
        gains = [effects.get(action.target_check, 0.0) for effects in action.predicted_effects.values()]
        lcb = min(gains) - action.uncertainty_ps
        return (
            lcb
            - planner.power_risk_weight * action.predicted_costs.total_power_increase_pct
            - planner.area_risk_weight * action.predicted_costs.area_increase_pct
            - planner.physical_risk_weight * action.physical_risk
            - planner.uncertainty_risk_weight * action.uncertainty_ps
        )

    def _unsafe_side_effect(
        self, action: ECOAction, members: list[Endpoint], target_check: str
    ) -> str | None:
        margins = {
            "setup": self.contract.hard_constraints.setup.margin_ps,
            "hold": self.contract.hard_constraints.hold.margin_ps,
        }
        for endpoint in members:
            for scenario in self.design.active_scenarios:
                baseline = endpoint.scenario_slacks[scenario]
                for check in ("setup", "hold"):
                    before = getattr(baseline, check)
                    effect = action.predicted_effects[scenario].get(check, 0.0)
                    after = before + effect
                    if before >= margins[check] and after < margins[check]:
                        return (
                            f"{action.target_group}: {action.action_type.value} rejected; "
                            f"{endpoint.endpoint_id}/{scenario}/{check} shadow protection"
                        )
                    if check != target_check and before < margins[check] and after < before:
                        return (
                            f"{action.target_group}: {action.action_type.value} rejected; "
                            f"existing {check} violation would worsen"
                        )
        return None

    @staticmethod
    def _worst_endpoint(endpoints: list[Endpoint], check: str) -> Endpoint:
        return min(
            endpoints,
            key=lambda endpoint: min(
                getattr(slack, check) for slack in endpoint.scenario_slacks.values()
            ),
        )
