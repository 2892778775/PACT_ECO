from __future__ import annotations

import pytest

from pact_eco.adapters.mock_implementation import MockImplementationAdapter
from pact_eco.errors import StateTransitionError
from pact_eco.models.trial import TrialStatus, Verdict
from pact_eco.orchestration.local import make_observation
from pact_eco.planner.portfolio import build_repair_plan
from pact_eco.stopping.policy import StoppingPolicy
from pact_eco.stopping.rescue import RescueController
from pact_eco.verifier.incumbent import IncumbentSelection
from tests.m2_helpers import basic_truth
from tests.m3_helpers import config_with


def test_g17_probability_stop_is_more_conservative_without_incumbent(
    basic_design, run_config, contract, action_templates
):
    config = config_with(run_config, run={"stopping_mode": "enforce"}, models={"early_stop_probability": 0.6})
    plan = build_repair_plan(basic_design, contract, config, action_templates)
    observation = make_observation(
        "job_test", "legalize", 1, "after_legalization",
        {"information_completion": 0.5, "setup_wns_ps": 0.0, "hold_wns_ps": 0.0},
    )
    policy = StoppingPolicy(plan=plan, contract=contract, config=config)
    without = policy.probability_decision(observation, incumbent=None)
    assert without is not None and without.incumbent_present is False
    assert without.threshold == pytest.approx(0.15)
    assert without.decision == "continue"
    verdict = Verdict(
        verdict="ACCEPT", trial_id="trial_incumbent", signoff_ref="signoff_incumbent",
        reasons=[], contract_hash=contract.content_hash, verifier_version="test", synthetic=True,
    )
    incumbent = IncumbentSelection(
        run_id=plan.run_id, trial_id="trial_incumbent", plan_id="plan_incumbent",
        signoff_id="signoff_incumbent", verdict=verdict,
        ordered_objective_values={"higher_min_setup_margin": 0.0, "higher_min_hold_margin": 0.0},
        synthetic=True,
    )
    with_incumbent = policy.probability_decision(observation, incumbent=incumbent)
    assert with_incumbent is not None and with_incumbent.incumbent_present is True
    assert with_incumbent.threshold == pytest.approx(0.6)
    assert with_incumbent.decision == "stop"
    assert with_incumbent.probability_better_than_incumbent is not None


def test_rescue_flow_limit_is_checked_before_another_attempt(
    basic_design, run_config, contract, action_templates
):
    plan = build_repair_plan(basic_design, contract, run_config, action_templates)
    observation = make_observation(
        "job_test", "extract", 3, "after_extraction",
        {"rescue_residual_ps": 20.0, "area_increase_pct": 0.0, "total_power_increase_pct": 0.0},
    )
    from tests.unit.test_trial_state import make_record

    record = make_record(TrialStatus.EXTRACTING)
    record.rescue_flows_used = 1
    selection = RescueController(
        plan=plan, contract=contract, config=run_config, templates=action_templates
    ).select(observation, record, budget={"allowed": True})
    assert selection.action is None
    assert selection.decision.decision == "continue"
    assert selection.decision.reason == "rescue_flow_limit_reached"


def test_mock_adapter_rejects_a_second_rescue_flow(basic_design, run_config, contract, action_templates):
    truth = basic_truth()
    truth.rescue_outcome = "success"
    plan = build_repair_plan(basic_design, contract, run_config, action_templates)
    adapter = MockImplementationAdapter(plan.combined_l2, truth, plan.trial_id)
    job_id = adapter.apply(plan.change_set, "baseline")
    adapter.legalize(job_id)
    adapter.route(job_id)
    adapter.extract(job_id)
    action = next(action for action in plan.candidate_actions if action.action_id not in {item.action_id for item in plan.actions})
    adapter.rescue(job_id, action)
    with pytest.raises(StateTransitionError) as error:
        adapter.rescue(job_id, action)
    assert error.value.diagnostic.error_code == "PACT-STATE-003"
