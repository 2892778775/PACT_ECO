"""Shared deterministic EngineerOverride scope matching and precedence."""

from __future__ import annotations

from pact_eco.models.action import ECOAction
from pact_eco.models.policy import EngineerOverride, OverrideScope

SCOPE_ORDER = ["action", "plan", "trial", "region", "scenario", "design", "project", "global"]


def override_sort_key(override: EngineerOverride) -> tuple[int, int, str]:
    return (SCOPE_ORDER.index(override.scope.type), override.priority, override.override_id)


def scope_matches(
    scope: OverrideScope,
    *,
    design_id: str,
    project_family: str,
    plan_id: str | None = None,
    trial_id: str | None = None,
    action: ECOAction | None = None,
    scenario: str | None = None,
) -> bool:
    if scope.design_id is not None and scope.design_id != design_id:
        return False
    if scope.project_id is not None and scope.project_id != project_family:
        return False
    if scope.plan_id is not None and scope.plan_id != plan_id:
        return False
    if scope.trial_id is not None and scope.trial_id != trial_id:
        return False
    if scope.region_id is not None and (action is None or scope.region_id != action.region):
        return False
    if scope.scenario_ids and (scenario is None or scenario not in scope.scenario_ids):
        return False
    if scope.action_ids and (action is None or action.action_id not in scope.action_ids):
        return False
    return True


def effect_targets_action(override: EngineerOverride, action: ECOAction) -> bool:
    return not override.effect.action_types or action.action_type.value in override.effect.action_types
