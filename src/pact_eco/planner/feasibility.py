"""Joint target/tolerance feasibility checks for M3 trial templates."""

from __future__ import annotations

from pact_eco.errors import ConfigError, diagnostic
from pact_eco.models.config import RunConfig
from pact_eco.models.contract import QoRContract
from pact_eco.models.trial import TrialConfig


def validate_trial_feasibility(trial: TrialConfig, contract: QoRContract, config: RunConfig) -> None:
    """Reject impossible coupled settings without silently editing the hard contract."""

    issues: list[str] = []
    for check in ("setup", "hold"):
        target = getattr(trial.targets, f"{check}_margin_ps")
        hard = getattr(contract.hard_constraints, check).margin_ps
        if target < hard:
            issues.append(f"{check} target {target} ps is below the hard-contract margin {hard} ps")
        if target > config.repair.max_setup_hold_margin_ps:
            issues.append(f"{check} target exceeds the configured feasible target ceiling")
    if trial.targets.lookahead_margin_ps < trial.targets.near_critical_margin_ps:
        issues.append("lookahead margin must be >= near-critical margin")
    if not trial.allowed_methods:
        issues.append("the template/global repair whitelist intersection is empty")
    if trial.budgets.buffer_count > config.repair.max_buffer_actions:
        # A looser local tolerance is redundant, not a reason to weaken the global limit.
        trial.budgets.buffer_count = config.repair.max_buffer_actions
    if trial.budgets.displacement_um > config.repair.max_displacement_um:
        trial.budgets.displacement_um = config.repair.max_displacement_um
    if trial.physical_policy.max_displacement_um > config.repair.max_displacement_um:
        trial.physical_policy.max_displacement_um = config.repair.max_displacement_um
    if issues:
        raise ConfigError(
            diagnostic(
                "PACT-CFG-010",
                "Trial target/tolerance combination is infeasible.",
                trial_id=trial.trial_id,
                evidence={"template": trial.config_source, "issues": issues},
                recommended_actions=[
                    "Choose a feasible built-in template or jointly adjust its targets and tolerances.",
                    "Do not relax the global QoRContract to make a local trial feasible.",
                ],
                impact={"run_started": False, "contract_changed": False},
                owner="user",
            )
        )
