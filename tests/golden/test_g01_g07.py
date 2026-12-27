from __future__ import annotations

from copy import deepcopy

from pact_eco.adapters.mock_dmsa import load_design_manifest
from pact_eco.dmsa.combined_plan import CombinedPlanEvaluator
from pact_eco.models.action import ActionType
from pact_eco.models.manifest import DesignManifest
from tests.conftest import plan_for, validated_copy


def test_g01_low_disruption_vt_swap_repairs_setup(basic_design, run_config, contract, action_templates):
    plan = plan_for(basic_design, run_config, contract, action_templates)
    assert not plan.abstained
    assert [action.action_type for action in plan.actions] == [ActionType.VT_SWAP]
    assert plan.combined_l2.passed
    assert plan.combined_l2.timing["func_ss"]["setup"].tns_ps == 0.0
    assert plan.change_set is not None and plan.change_set.fidelity == "L2"
    assert plan.synthetic and plan.combined_l2.synthetic


def test_g02_long_net_buffer_wins_and_physical_risk_visible(project_root, run_config, contract, action_templates):
    design = load_design_manifest(project_root / "fixtures/design_physical_fail.yaml")
    plan = plan_for(design, run_config, contract, action_templates)
    assert [action.action_type for action in plan.actions] == [ActionType.BUFFER_INSERTION]
    assert plan.actions[0].physical_risk > 0.5
    assert plan.combined_l2.passed
    assert plan.combined_l2.side_effects.buffer_count == 1


def test_g03_setup_fix_causing_hold_violation_is_replaced(project_root, run_config, contract, action_templates):
    design = load_design_manifest(project_root / "fixtures/design_hold_conflict.yaml")
    plan = plan_for(design, run_config, contract, action_templates)
    assert ActionType.VT_SWAP not in [action.action_type for action in plan.candidate_actions]
    assert [action.action_type for action in plan.actions] == [ActionType.SIZING]
    assert plan.combined_l2.passed
    assert any("shadow protection" in reason for reason in plan.abstain_reasons)


def test_g04_small_hold_gap_uses_low_cost_delay(basic_design, run_config, contract, action_templates):
    raw = deepcopy(basic_design.model_dump(mode="python"))
    raw["endpoints"] = [raw["endpoints"][0]]
    raw["endpoints"][0]["scenario_slacks"]["func_ss"] = {"setup": 100.0, "hold": -10.0}
    raw["endpoints"][0]["scenario_slacks"]["func_ff"] = {"setup": 100.0, "hold": 20.0}
    design = DesignManifest.model_validate(raw)
    plan = plan_for(design, run_config, contract, action_templates)
    assert [action.action_type for action in plan.actions] == [ActionType.DELAY_INSERTION]
    assert plan.combined_l2.passed
    assert plan.combined_l2.side_effects.total_power_increase_pct <= 0.1


def test_g05_shared_bottleneck_merges_candidates(basic_design, run_config, contract, action_templates):
    raw = deepcopy(basic_design.model_dump(mode="python"))
    duplicate = deepcopy(raw["endpoints"][0])
    duplicate["endpoint_id"] = "ep_shared_002"
    raw["endpoints"].append(duplicate)
    design = DesignManifest.model_validate(raw)
    plan = plan_for(design, run_config, contract, action_templates)
    group_actions = [action for action in plan.candidate_actions if action.target_group == "driver_001"]
    assert len(group_actions) == 2  # one VT and one sizing alternative, not one per endpoint
    assert len(plan.actions) == 1
    assert set(plan.actions[0].target_endpoints) == {"ep_001", "ep_shared_002"}


def test_g06_near_critical_shadow_path_is_protected(basic_design, run_config, contract, action_templates):
    raw = deepcopy(basic_design.model_dump(mode="python"))
    raw["endpoints"] = [raw["endpoints"][0]]
    raw["endpoints"][0]["scenario_slacks"]["func_ss"] = {"setup": 100.0, "hold": -10.0}
    raw["endpoints"][0]["scenario_slacks"]["func_ff"] = {"setup": 100.0, "hold": 20.0}
    near = deepcopy(raw["endpoints"][0])
    near["endpoint_id"] = "ep_near_v1"
    near["scenario_slacks"]["func_ss"] = {"setup": 2.0, "hold": 80.0}
    near["scenario_slacks"]["func_ff"] = {"setup": 50.0, "hold": 80.0}
    raw["endpoints"].append(near)
    design = DesignManifest.model_validate(raw)
    plan = plan_for(design, run_config, contract, action_templates)
    assert ActionType.DELAY_INSERTION not in [action.action_type for action in plan.candidate_actions]
    assert [action.action_type for action in plan.actions] == [ActionType.SLOW_CELL]
    assert "ep_near_v1" in plan.lookahead.v1_endpoint_ids
    assert plan.combined_l2.passed


def test_g07_l2_combined_gain_is_not_sum_of_independent_gains(basic_design, run_config, contract, action_templates):
    plan = plan_for(basic_design, run_config, contract, action_templates)
    sizing = next(action for action in plan.candidate_actions if action.action_type == ActionType.SIZING)
    actions = [plan.actions[0], sizing]
    evaluator = CombinedPlanEvaluator(basic_design, contract, run_config)
    l1 = evaluator.evaluate(actions, "plan_interaction_test", "L1")
    l2 = evaluator.evaluate(actions, "plan_interaction_test", "L2")
    assert l2.total_interaction_penalty_ps > 0.0
    assert l2.predicted_slacks["ep_001"]["func_ss"].setup < l1.predicted_slacks["ep_001"]["func_ss"].setup
    assert "combined_interaction" in l2.information_release
    assert "combined_interaction" not in l1.information_release
