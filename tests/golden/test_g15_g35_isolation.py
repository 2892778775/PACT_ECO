from __future__ import annotations

import json
from copy import deepcopy

from pact_eco.models.action import ActionType
from pact_eco.models.config import RunConfig
from pact_eco.models.manifest import DesignManifest
from tests.conftest import plan_for


def test_g15_missing_dmsa_capability_abstains(basic_design, run_config, contract, action_templates):
    raw = deepcopy(basic_design.model_dump(mode="python"))
    raw["capabilities"]["fix_eco_timing"] = False
    design = DesignManifest.model_validate(raw)
    plan = plan_for(design, run_config, contract, action_templates)
    assert plan.abstained
    assert not plan.actions
    assert plan.change_set is None
    assert any("missing capability fix_eco_timing" in reason for reason in plan.abstain_reasons)


def test_g35_action_whitelist_cannot_be_bypassed(project_root, run_config, contract, action_templates):
    from pact_eco.adapters.mock_dmsa import load_design_manifest

    design = load_design_manifest(project_root / "fixtures/design_physical_fail.yaml")
    raw = run_config.model_dump(mode="python")
    raw["repair"]["allowed_methods"] = ["vt_swap", "sizing"]
    config = RunConfig.model_validate(raw)
    plan = plan_for(design, config, contract, action_templates)
    assert all(action.action_type != ActionType.BUFFER_INSERTION for action in plan.candidate_actions)
    assert all(action.action_type != ActionType.BUFFER_INSERTION for action in plan.actions)
    assert plan.abstained


def test_g35_excluded_region_cannot_generate_plan(basic_design, run_config, contract, action_templates):
    raw = run_config.model_dump(mode="python")
    raw["repair"]["excluded_regions"] = ["R1"]
    config = RunConfig.model_validate(raw)
    plan = plan_for(basic_design, config, contract, action_templates)
    assert not plan.actions
    assert plan.abstained
    assert any("excluded by user region policy" in reason for reason in plan.abstain_reasons)


def test_clock_skew_dominance_abstains_instead_of_buffering(basic_design, run_config, contract, action_templates):
    raw = deepcopy(basic_design.model_dump(mode="python"))
    raw["endpoints"] = [raw["endpoints"][0]]
    raw["endpoints"][0]["root_cause"] = {
        "cell_delay": 0.05, "net_delay": 0.02, "input_slew": 0.01,
        "clock_skew": 0.90, "si_delta": 0.02,
    }
    design = DesignManifest.model_validate(raw)
    plan = plan_for(design, run_config, contract, action_templates)
    assert plan.abstained
    assert not plan.actions
    assert any("clock_skew dominates" in reason for reason in plan.abstain_reasons)


def test_no_hidden_truth_or_mock_acceptance_leaks_into_plan(basic_design, run_config, contract, action_templates):
    first = plan_for(basic_design, run_config, contract, action_templates)
    second = plan_for(basic_design, run_config, contract, action_templates)
    assert first.model_dump(mode="json") == second.model_dump(mode="json")
    serialized = json.dumps(first.model_dump(mode="json"), sort_keys=True)
    assert "mock_truth" not in serialized
    assert "hidden_signoff" not in serialized
    assert "implementation_residual" not in serialized
    assert first.combined_l2.information_release == [
        "baseline_reports", "L2_predictions", "combined_interaction", "shadow_V1", "lookahead_V2"
    ]
    assert first.synthetic is True
