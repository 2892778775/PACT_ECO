"""Single-flow, high-predictability rescue selection under explicit budgets."""

from __future__ import annotations

from dataclasses import dataclass

from pact_eco.models.action import ActionType, ECOAction
from pact_eco.models.config import RunConfig
from pact_eco.models.contract import QoRContract
from pact_eco.models.orchestration import FlowObservation
from pact_eco.models.trial import RepairPlan, StopDecision, TrialRecord

_MAX_RESCUE_RESIDUAL_PS = 50.0
_HIGH_PREDICTABILITY_RISKS = {"A", "B"}
_FORBIDDEN_RESCUE_ACTIONS = {
    ActionType.BUFFER_INSERTION,
    ActionType.BUFFER_REMOVAL,
    ActionType.CLOCK_ECO,
    ActionType.COMPLEX_SI_ECO,
}


@dataclass(frozen=True)
class RescueSelection:
    decision: StopDecision
    action: ECOAction | None = None


class RescueController:
    def __init__(self, *, plan: RepairPlan, contract: QoRContract, config: RunConfig, templates: list) -> None:
        self.plan = plan
        self.contract = contract
        self.config = config
        self.templates = {
            (template.template_id, template.template_version): template
            for template in templates
        }

    def select(
        self,
        observation: FlowObservation,
        record: TrialRecord,
        *,
        budget: dict[str, object],
    ) -> RescueSelection:
        residual = observation.qor.get("rescue_residual_ps", 0.0)
        reason = "no_rescue_residual"
        action = None
        if residual <= 0.0:
            return self._continue(observation, reason)
        policy = record.config.rescue_policy
        if not policy.enabled:
            reason = "rescue_disabled"
        elif residual > _MAX_RESCUE_RESIDUAL_PS:
            reason = "rescue_residual_outside_coverage"
        elif record.rescue_flows_used >= min(policy.max_flows_per_trial, 1):
            reason = "rescue_flow_limit_reached"
        elif not budget.get("allowed", False):
            reason = f"rescue_budget_unavailable:{budget.get('reason', 'unknown')}"
        else:
            action = self._select_action(observation, record)
            if action is None:
                reason = "no_whitelisted_high_predictability_rescue_action"
        if action is None:
            return self._continue(observation, reason)
        return RescueSelection(
            decision=StopDecision(
                decision="rescue",
                reason="covered_residual_with_whitelisted_action_and_budget",
                model_version="rescue-whitelist-v1",
                shadow_only=False,
                checkpoint=observation.checkpoint,
            ),
            action=action,
        )

    def _select_action(self, observation: FlowObservation, record: TrialRecord) -> ECOAction | None:
        selected_ids = {action.action_id for action in self.plan.actions}
        candidates = sorted(
            self.plan.candidate_actions,
            key=lambda action: (action.action_id in selected_ids, -action.score, action.action_id),
        )
        rescue_allowed = set(record.config.rescue_policy.allowed_actions)
        global_allowed = {method.value for method in self.config.repair.allowed_methods}
        side = observation.qor
        hard = self.contract.hard_constraints
        reserve_area = record.config.rescue_policy.reserve_area_pct
        reserve_power = record.config.rescue_policy.reserve_power_pct
        for action in candidates:
            template = self.templates.get((action.template_id, action.template_version))
            if template is None or not template.allowed_rescue_usage:
                continue
            if template.risk_class not in _HIGH_PREDICTABILITY_RISKS:
                continue
            if not template.same_footprint or not template.same_pin_geometry:
                continue
            if action.action_type in _FORBIDDEN_RESCUE_ACTIONS:
                continue
            if action.action_type.value not in rescue_allowed.intersection(global_allowed):
                continue
            costs = action.predicted_costs
            projected_area = side.get("area_increase_pct", 0.0) + costs.area_increase_pct + reserve_area
            projected_power = side.get("total_power_increase_pct", 0.0) + costs.total_power_increase_pct + reserve_power
            if projected_area > hard.area_increase_pct_max or projected_power > hard.total_power_increase_pct_max:
                continue
            return action.model_copy(deep=True)
        return None

    @staticmethod
    def _continue(observation: FlowObservation, reason: str) -> RescueSelection:
        return RescueSelection(
            decision=StopDecision(
                decision="continue",
                reason=reason,
                model_version="rescue-whitelist-v1",
                shadow_only=False,
                checkpoint=observation.checkpoint,
            )
        )
