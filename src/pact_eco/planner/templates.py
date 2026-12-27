"""Six deterministic, complementary M3 trial configurations."""

from __future__ import annotations

from typing import Literal

from pact_eco.models.action import ActionType
from pact_eco.models.base import PactModel
from pact_eco.models.config import RunConfig
from pact_eco.models.contract import QoRContract
from pact_eco.models.manifest import DesignManifest
from pact_eco.models.trial import (
    DMSAPolicy,
    LocalSoftBudgets,
    PhysicalPolicy,
    RescuePolicy,
    RuntimeBudget,
    TrialConfig,
    TrialTargets,
)
from pact_eco.planner.feasibility import validate_trial_feasibility

TemplateName = Literal["default", "robust", "physical_safe", "power_safe", "hold_safe", "exploratory"]
TEMPLATE_ORDER: tuple[str, ...] = (
    "default",
    "robust",
    "physical_safe",
    "power_safe",
    "hold_safe",
    "exploratory",
)


class TrialTemplate(PactModel):
    name: TemplateName
    targets: TrialTargets
    budgets: LocalSoftBudgets
    allowed_methods: list[ActionType]
    physical_policy: PhysicalPolicy
    dmsa_policy: DMSAPolicy


def _methods(*names: ActionType) -> list[ActionType]:
    return list(names)


_ALL_METHODS = _methods(
    ActionType.VT_SWAP,
    ActionType.SIZING,
    ActionType.BUFFER_INSERTION,
    ActionType.DELAY_INSERTION,
    ActionType.SLOW_CELL,
)
_LOW_DISRUPTION_METHODS = _methods(
    ActionType.VT_SWAP,
    ActionType.SIZING,
    ActionType.DELAY_INSERTION,
    ActionType.SLOW_CELL,
)

_BUILTIN = {
    "default": TrialTemplate(
        name="default",
        targets=TrialTargets(),
        budgets=LocalSoftBudgets(),
        allowed_methods=_ALL_METHODS,
        physical_policy=PhysicalPolicy(),
        dmsa_policy=DMSAPolicy(),
    ),
    "robust": TrialTemplate(
        name="robust",
        targets=TrialTargets(setup_margin_ps=20.0, hold_margin_ps=20.0, near_critical_margin_ps=40.0, lookahead_margin_ps=150.0),
        budgets=LocalSoftBudgets(area_increase_pct=4.0, total_power_increase_pct=4.0, buffer_count=12, displacement_um=30.0),
        allowed_methods=_ALL_METHODS,
        physical_policy=PhysicalPolicy(max_displacement_um=30.0, physical_fidelity="L2"),
        dmsa_policy=DMSAPolicy(effort="high"),
    ),
    "physical_safe": TrialTemplate(
        name="physical_safe",
        targets=TrialTargets(near_critical_margin_ps=25.0),
        budgets=LocalSoftBudgets(area_increase_pct=1.0, total_power_increase_pct=1.5, buffer_count=0, displacement_um=2.0),
        allowed_methods=_LOW_DISRUPTION_METHODS,
        physical_policy=PhysicalPolicy(max_displacement_um=2.0, physical_fidelity="L2"),
        dmsa_policy=DMSAPolicy(options={"preference": "low_displacement"}),
    ),
    "power_safe": TrialTemplate(
        name="power_safe",
        targets=TrialTargets(),
        budgets=LocalSoftBudgets(area_increase_pct=1.0, total_power_increase_pct=0.5, buffer_count=4, displacement_um=10.0),
        allowed_methods=_LOW_DISRUPTION_METHODS,
        physical_policy=PhysicalPolicy(max_displacement_um=10.0),
        dmsa_policy=DMSAPolicy(options={"preference": "low_power"}),
    ),
    "hold_safe": TrialTemplate(
        name="hold_safe",
        targets=TrialTargets(hold_margin_ps=20.0, near_critical_margin_ps=30.0),
        budgets=LocalSoftBudgets(),
        allowed_methods=_ALL_METHODS,
        physical_policy=PhysicalPolicy(physical_fidelity="L2"),
        dmsa_policy=DMSAPolicy(effort="high", options={"preference": "hold_protection"}),
    ),
    "exploratory": TrialTemplate(
        name="exploratory",
        targets=TrialTargets(setup_margin_ps=10.0, hold_margin_ps=5.0, near_critical_margin_ps=30.0, lookahead_margin_ps=125.0),
        budgets=LocalSoftBudgets(area_increase_pct=3.0, total_power_increase_pct=3.0, buffer_count=10, displacement_um=25.0),
        allowed_methods=_ALL_METHODS,
        physical_policy=PhysicalPolicy(max_displacement_um=25.0),
        dmsa_policy=DMSAPolicy(effort="high", options={"candidate_order": "alternate"}),
    ),
}


def get_trial_template(name: str) -> TrialTemplate:
    if name not in _BUILTIN:
        raise ValueError(f"Unknown trial template {name}; choose one of {', '.join(TEMPLATE_ORDER)}")
    return _BUILTIN[name].model_copy(deep=True)


def build_trial_config(
    design: DesignManifest,
    contract: QoRContract,
    config: RunConfig,
    *,
    trial_id: str,
    template_name: str,
    model_versions: dict[str, str],
) -> TrialConfig:
    template = get_trial_template(template_name)
    # Excluded regions and the global repair whitelist always remain intersected.
    allowed = [
        method for method in template.allowed_methods
        if method in set(config.repair.allowed_methods)
    ]
    targets = template.targets.model_copy(update={
        "near_critical_margin_ps": max(
            template.targets.near_critical_margin_ps,
            config.planner.near_critical_margin_ps,
        ),
        "lookahead_margin_ps": max(
            template.targets.lookahead_margin_ps,
            config.planner.lookahead_margin_ps,
        ),
    })
    physical = template.physical_policy.model_copy(update={
        "excluded_regions": sorted(set(design.excluded_regions).union(config.repair.excluded_regions)),
    })
    trial = TrialConfig(
        trial_id=trial_id,
        baseline_id=design.baseline.baseline_id,
        config_source=template_name,
        seed=config.run.seed,
        targets=targets,
        budgets=template.budgets,
        allowed_methods=[method.value for method in allowed],
        physical_policy=physical,
        dmsa_policy=template.dmsa_policy,
        rescue_policy=RescuePolicy(
            enabled=config.rescue.enabled,
            max_flows_per_trial=config.rescue.max_flows_per_trial,
            allowed_actions=[action.value for action in config.rescue.allowed_actions],
            reserve_area_pct=config.rescue.reserve_area_pct,
            reserve_power_pct=config.rescue.reserve_power_pct,
        ),
        runtime_budget=RuntimeBudget(
            max_wall_minutes=config.resources.max_wall_minutes,
            max_cpu_hours=config.resources.max_total_cpu_hours,
            max_dmsa_workers=config.resources.max_dmsa_workers,
        ),
        model_versions=model_versions,
    )
    validate_trial_feasibility(trial, contract, config)
    return trial
