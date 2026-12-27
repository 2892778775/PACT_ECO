"""M1 plan construction with M3 complementary trial-template configurations."""

from __future__ import annotations

from collections import defaultdict

from pact_eco.adapters.mock_dmsa import MockDMSAAdapter
from pact_eco.models.action import ActionType, ECOAction
from pact_eco.models.config import RunConfig
from pact_eco.models.contract import QoRContract
from pact_eco.models.manifest import DesignManifest
from pact_eco.models.qor import LookaheadReport, PlanEvaluation
from pact_eco.models.trial import PlanExplanation, RepairPlan
from pact_eco.history.warm_start import WarmStartService
from pact_eco.planner.templates import build_trial_config
from pact_eco.utils.ids import stable_digest, stable_id

_ACTION_PRIORITY = {
    ActionType.VT_SWAP: 0,
    ActionType.SIZING: 1,
    ActionType.DELAY_INSERTION: 2,
    ActionType.SLOW_CELL: 3,
    ActionType.BUFFER_INSERTION: 4,
}


def build_repair_plan(
    design: DesignManifest,
    contract: QoRContract,
    config: RunConfig,
    templates: list,
    *,
    template_name: str = "default",
    identity: tuple[str, str, str] | None = None,
) -> RepairPlan:
    warm_start = (
        WarmStartService(
            design=design,
            contract=contract,
            config=config,
            config_source=template_name,
            plan_id=identity[2] if identity else None,
            trial_id=identity[1] if identity else None,
        ).load()
        if config.history.enabled else None
    )
    config_hash = stable_digest(
        contract.model_dump(mode="json"),
        config.model_dump(mode="json"),
        warm_start.fingerprint if warm_start is not None else "global-default",
    )
    run_id = stable_id("run", design.design_id, design.baseline.baseline_id, config.run.seed, config_hash)
    trial_id = stable_id("trial", run_id, template_name)
    plan_id = stable_id("plan", design.design_id, trial_id, config_hash)
    if identity is not None:
        run_id, trial_id, plan_id = identity
    model_versions = {
        "residual": "warm-start-v1" if warm_start is not None else "global-prior-v1",
        "policy_pack": config.upgrades.active_policy_pack,
    }
    if warm_start is not None:
        model_versions["warm_start_fingerprint"] = warm_start.fingerprint
    trial_config = build_trial_config(
        design,
        contract,
        config,
        trial_id=trial_id,
        template_name=template_name,
        model_versions=model_versions,
    )
    adapter = MockDMSAAdapter(design, contract, config, templates, plan_id, warm_start=warm_start)
    candidates = adapter.generate_candidates(trial_config)
    batch = adapter.last_batch
    assert batch is not None
    grouped: dict[tuple[str, str], list[ECOAction]] = defaultdict(list)
    for action in candidates:
        grouped[(action.target_group, action.target_check)].append(action)
    for options in grouped.values():
        options.sort(key=lambda action: (-action.score, _ACTION_PRIORITY[action.action_type], action.action_id))
        if trial_config.dmsa_policy.options.get("candidate_order") == "alternate" and len(options) > 1:
            options.append(options.pop(0))

    selected = [options[0] for _, options in sorted(grouped.items())]
    l1 = adapter.evaluator.evaluate(selected, plan_id, "L1") if selected else None
    l2 = adapter.evaluator.evaluate(selected, plan_id, "L2") if selected else None
    selected, l1, l2 = _replan_if_needed(adapter, plan_id, grouped, selected, l1, l2)
    required = _required_repair_keys(design, contract)
    missing = sorted(required - set(grouped))
    abstain_reasons = list(batch.abstain_reasons)
    if missing:
        abstain_reasons.extend(f"No permitted candidate for {group}/{check}" for group, check in missing)
    abstained = not selected or bool(missing) or bool(l2 and not l2.passed)
    if l2 and not l2.passed:
        abstain_reasons.append("L2 combined evaluation did not meet the hard QoR contract")
    abstain_reasons = sorted(set(abstain_reasons))

    plan = RepairPlan(
        plan_id=plan_id,
        run_id=run_id,
        trial_id=trial_id,
        baseline_id=design.baseline.baseline_id,
        design_id=design.design_id,
        config_hash=config_hash,
        config_source=template_name,
        actions=selected,
        candidate_actions=candidates,
        independent_evaluations=[adapter.evaluate_candidate(action, "L1") for action in selected],
        combined_l1=l1,
        combined_l2=l2,
        lookahead=l2.lookahead if l2 else LookaheadReport(),
        abstained=abstained,
        abstain_reasons=abstain_reasons,
        model_versions=trial_config.model_versions,
        warm_start=warm_start.summary() if warm_start is not None else None,
        synthetic=True,
    )
    if selected and not abstained:
        plan.change_set = adapter.export_change_set(plan)
    plan.explanation = _explain(plan, batch.root_causes)
    return plan


def _replan_if_needed(adapter, plan_id, grouped, selected, l1, l2):
    if l2 is None or l2.passed:
        return selected, l1, l2
    best = selected
    best_key = _evaluation_rank(l2)
    for key, options in sorted(grouped.items()):
        if len(options) < 2:
            continue
        current_index = next(
            (index for index, action in enumerate(best) if (action.target_group, action.target_check) == key),
            None,
        )
        if current_index is None:
            continue
        for alternative in options[1:]:
            trial = list(best)
            trial[current_index] = alternative
            trial_l1 = adapter.evaluator.evaluate(trial, plan_id, "L1")
            trial_l2 = adapter.evaluator.evaluate(trial, plan_id, "L2")
            if trial_l2.passed:
                return trial, trial_l1, trial_l2
            if _evaluation_rank(trial_l2) < best_key:
                best, l1, l2 = trial, trial_l1, trial_l2
                best_key = _evaluation_rank(l2)
    return best, l1, l2


def _evaluation_rank(evaluation: PlanEvaluation) -> tuple:
    worst_tns = sum(metrics.tns_ps for checks in evaluation.timing.values() for metrics in checks.values())
    total_nvp = sum(metrics.nvp for checks in evaluation.timing.values() for metrics in checks.values())
    return (total_nvp, -worst_tns, len(evaluation.hard_constraint_violations))


def _required_repair_keys(design: DesignManifest, contract: QoRContract) -> set[tuple[str, str]]:
    keys: set[tuple[str, str]] = set()
    for endpoint in design.endpoints:
        for slack in endpoint.scenario_slacks.values():
            if slack.setup < contract.hard_constraints.setup.margin_ps:
                keys.add((endpoint.shared_group, "setup"))
            if slack.hold < contract.hard_constraints.hold.margin_ps:
                keys.add((endpoint.shared_group, "hold"))
    return keys


def _explain(plan: RepairPlan, dominant_root_causes: dict[str, str]) -> PlanExplanation:
    selected = {action.action_id for action in plan.actions}
    alternatives = [
        f"{action.action_id}: {action.action_type.value} score={action.score:.3f}"
        for action in plan.candidate_actions
        if action.action_id not in selected
    ]
    root_causes = dict(sorted(dominant_root_causes.items()))
    actions = [
        f"{action.action_type.value} on {action.target_group} for {action.target_check}; "
        f"prediction [{action.prediction_interval.lower_ps:.2f}, {action.prediction_interval.upper_ps:.2f}] ps; "
        f"score={action.score:.3f}"
        for action in plan.actions
    ]
    effects = plan.combined_l2.side_effects.model_dump() if plan.combined_l2 else {}
    prediction = (
        f"L1 passed={plan.combined_l1.passed}, L2 passed={plan.combined_l2.passed}, "
        f"interaction penalty={plan.combined_l2.total_interaction_penalty_ps:.3f} ps"
        if plan.combined_l1 and plan.combined_l2
        else "No combined evaluation: no repair actions selected"
    )
    return PlanExplanation(
        root_causes=root_causes,
        action_summaries=actions,
        prediction_summary=prediction,
        qor_side_effects=effects,
        alternatives=alternatives,
        abstain_reasons=plan.abstain_reasons,
    )
