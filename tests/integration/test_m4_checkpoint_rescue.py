from __future__ import annotations

import json

import pytest

from pact_eco.errors import SimulatedCrashError
from pact_eco.models.qor import QoRSideEffects
from pact_eco.models.trial import TrialStatus
from pact_eco.ops.recovery import RunJournal
from pact_eco.planner.portfolio import build_repair_plan
from pact_eco.utils.jsonl import read_jsonl
from tests.m2_helpers import basic_truth, engine_for
from tests.m3_helpers import config_with


def _rescue_truth(*, outcome="success"):
    truth = basic_truth()
    truth.hidden_signoff_slacks["ep_001"]["func_ss"].setup = -12.0
    truth.rescue_residual_ps = 20.0
    truth.rescue_outcome = outcome
    truth.rescue_signoff_gain_ps = 25.0
    return truth


def test_g08_g14_unrecoverable_power_stops_censors_and_releases(
    basic_design, run_config, contract, action_templates, tmp_path
):
    truth = basic_truth()
    truth.checkpoint_side_effects["after_legalization"] = QoRSideEffects(
        total_power_increase_pct=contract.hard_constraints.total_power_increase_pct_max + 10.0
    )
    result = engine_for(basic_design, contract, run_config, action_templates, truth, tmp_path).run(["default"])
    execution = result.executions[0]
    record = execution.record
    assert result.summary.status == "NO_CLEAN_INCUMBENT"
    assert record.status == TrialStatus.STOPPED
    assert record.censored and record.signoff_ref is None and record.verdict is None
    assert execution.signoff is None and execution.error is None
    assert execution.receipt.complete is False
    assert execution.receipt.actual_usage["stages_completed"] == 2.0
    assert execution.receipt.actual_usage["saved_compute_cpu_hours"] == pytest.approx(0.03)
    assert result.metrics.saved_compute_cpu_hours == pytest.approx(0.03)
    assert result.metrics.residual_sample_count == 0
    assert result.summary.active_lease_count == result.summary.orphan_job_count == 0
    assert not (result.run_dir / "trials" / record.trial_id / "signoff.json").exists()
    events = read_jsonl(result.run_dir / "events.jsonl")
    assert any(event["event_type"] == "early_stopped" for event in events)
    stopped = next(event for event in events if event["event_type"] == "early_stopped")
    assert stopped["payload"]["reason"] == "unrecoverable_power_violation"


def test_shadow_probability_advice_does_not_change_control_flow(
    basic_design, run_config, contract, action_templates, tmp_path
):
    truth = basic_truth()
    truth.checkpoint_wns["after_apply"] = {"setup": -10000.0, "hold": -10000.0}
    shadow = engine_for(basic_design, contract, run_config, action_templates, truth, tmp_path / "shadow").run(["default"])
    assert shadow.executions[0].record.status == TrialStatus.ACCEPTED
    advice = next(decision for decision in shadow.executions[0].record.decision_history if decision.decision == "stop")
    assert advice.shadow_only and advice.distribution is not None
    assert advice.distribution.p05 <= advice.distribution.p50 <= advice.distribution.p95
    assert shadow.executions[0].signoff is not None


def test_enforce_probability_stop_is_censored_and_saves_remaining_compute(
    basic_design, run_config, contract, action_templates, tmp_path
):
    config = config_with(run_config, run={"stopping_mode": "enforce"})
    truth = basic_truth()
    truth.checkpoint_wns["after_apply"] = {"setup": -10000.0, "hold": -10000.0}
    result = engine_for(basic_design, contract, config, action_templates, truth, tmp_path).run(["default"])
    record = result.executions[0].record
    assert record.status == TrialStatus.STOPPED
    assert record.censored and record.verdict is None
    assert record.decision_history[-1].decision == "stop"
    assert not record.decision_history[-1].shadow_only
    assert result.executions[0].receipt.actual_usage["saved_compute_cpu_hours"] == pytest.approx(0.04)
    assert result.summary.saved_compute_cpu_hours == pytest.approx(0.04)
    assert result.summary.active_lease_count == result.summary.orphan_job_count == 0


def test_g37_rescue_success_reuses_trial_lease_and_counts_second_eco_flow(
    basic_design, run_config, contract, action_templates, tmp_path
):
    result = engine_for(
        basic_design, contract, run_config, action_templates, _rescue_truth(), tmp_path
    ).run(["default"])
    execution = result.executions[0]
    record = execution.record
    assert record.status == TrialStatus.ACCEPTED
    assert record.rescue_flows_used == 1
    assert len(record.actual_actions) == 2
    assert execution.implementation.apply_execution_count == 1
    assert execution.signoff.side_effects.eco_flow_count == 2
    assert result.summary.eco_flow_count == 2
    usage = execution.receipt.actual_usage
    assert usage["rescue_cpu_hours"] == pytest.approx(0.01)
    assert usage["rescue_wall_minutes"] == pytest.approx(0.1)
    assert usage["rescue_disk_gb"] == pytest.approx(0.005)
    assert usage["rescue_lease_reused"] == 1.0
    assert usage["cpu_hours"] == pytest.approx(0.06)
    assert usage["wall_minutes"] == pytest.approx(0.6)
    assert result.summary.total_cpu_hours == pytest.approx(0.06)
    assert result.summary.wall_minutes == pytest.approx(0.6)
    assert result.summary.active_lease_count == result.summary.orphan_job_count == 0
    leases = json.loads((result.run_dir / "leases.json").read_text(encoding="utf-8"))
    resource_types = {lease["resource_type"] for lease in leases["leases"]}
    assert resource_types == {"parallel_slot", "implementation_license", "machine"}
    assert (result.run_dir / "trials" / record.trial_id / "rescue.json").exists()
    events = read_jsonl(result.run_dir / "events.jsonl")
    assert any(event["event_type"] == "rescue_completed" for event in events)


def test_rescue_failure_reaches_final_signoff_and_is_rejected(
    basic_design, run_config, contract, action_templates, tmp_path
):
    result = engine_for(
        basic_design, contract, run_config, action_templates, _rescue_truth(outcome="failure"), tmp_path
    ).run(["default"])
    execution = result.executions[0]
    assert execution.record.status == TrialStatus.REJECTED
    assert execution.record.rescue_flows_used == 1
    assert execution.signoff is not None
    assert execution.signoff.side_effects.eco_flow_count == 2
    assert execution.record.censored is False
    assert execution.error is None
    assert result.summary.active_lease_count == result.summary.orphan_job_count == 0


@pytest.mark.parametrize("field", ["max_cpu_hours", "max_wall_minutes", "max_disk_gb"])
def test_rescue_zero_budget_does_not_execute_additional_flow(
    basic_design, run_config, contract, action_templates, tmp_path, field
):
    config = config_with(run_config, rescue={field: 0.0})
    result = engine_for(
        basic_design, contract, config, action_templates, _rescue_truth(), tmp_path
    ).run(["default"])
    record = result.executions[0].record
    assert record.status == TrialStatus.REJECTED
    assert record.rescue_flows_used == 0
    assert any("rescue_budget_unavailable" in decision.reason for decision in record.decision_history)
    assert not (result.run_dir / "trials" / record.trial_id / "rescue.json").exists()
    assert result.summary.active_lease_count == result.summary.orphan_job_count == 0


def test_rescue_cost_above_reserved_budget_is_refused_before_execution(
    basic_design, run_config, contract, action_templates, tmp_path
):
    truth = _rescue_truth()
    truth.rescue_cpu_hours = run_config.rescue.max_cpu_hours + 0.01
    result = engine_for(basic_design, contract, run_config, action_templates, truth, tmp_path).run(["default"])
    record = result.executions[0].record
    assert record.rescue_flows_used == 0
    assert any("rescue_cost_exceeds_reserved_budget" in decision.reason for decision in record.decision_history)
    assert result.summary.active_lease_count == result.summary.orphan_job_count == 0


def test_rescue_whitelist_requires_action_template_and_global_permission(
    basic_design, run_config, contract, action_templates, tmp_path
):
    config = config_with(run_config, rescue={"allowed_actions": ["buffer_insertion"]})
    result = engine_for(
        basic_design, contract, config, action_templates, _rescue_truth(), tmp_path
    ).run(["default"])
    record = result.executions[0].record
    assert record.rescue_flows_used == 0
    assert any(decision.reason == "no_whitelisted_high_predictability_rescue_action" for decision in record.decision_history)


def test_rescue_crash_releases_jobs_and_marks_recovery_required(
    basic_design, run_config, contract, action_templates, tmp_path
):
    truth = _rescue_truth()
    truth.crash_during_rescue = True
    plan = build_repair_plan(basic_design, contract, run_config, action_templates)
    with pytest.raises(SimulatedCrashError) as error:
        engine_for(basic_design, contract, run_config, action_templates, truth, tmp_path).run(["default"])
    assert error.value.diagnostic.error_code == "PACT-STATE-027"
    run_dir = tmp_path / plan.run_id
    summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["active_lease_count"] == summary["orphan_job_count"] == 0
    assert summary["total_cpu_hours"] == pytest.approx(0.05)
    receipt = json.loads((run_dir / "trials" / plan.trial_id / "execution_receipt.json").read_text(encoding="utf-8"))
    assert receipt["actual_usage"]["rescue_cpu_hours"] == pytest.approx(0.01)
    journal = RunJournal.model_validate_json((run_dir / "journal.json").read_text(encoding="utf-8"))
    assert journal.status == "CRASHED" and journal.recovery_required
    leases = json.loads((run_dir / "leases.json").read_text(encoding="utf-8"))
    assert leases["reconciliation"]["reconciliation_required"] is False
