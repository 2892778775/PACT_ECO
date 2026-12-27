from __future__ import annotations

import pytest

from pact_eco.errors import SimulatedCrashError
from pact_eco.models.qor import QoRSideEffects
from pact_eco.models.risk import RiskFeatureVector, RiskGateFeatures, RiskReport
from pact_eco.models.trial import TrialStatus
from pact_eco.ops.recovery import JournalStore, RunJournal
from pact_eco.planner.portfolio import build_repair_plan
from pact_eco.utils.jsonl import read_jsonl
from tests.m2_helpers import basic_truth, engine_for
from tests.m3_helpers import config_with


DOMAINS = {"physical_drc", "static_ir", "dynamic_ir"}


def _design_with_risk(design, *, candidate, post_route=None):
    return design.model_copy(update={
        "risk_features": RiskGateFeatures(candidate=candidate, post_route=post_route)
    })


def _vector(score=0.1, confidence=0.9):
    return RiskFeatureVector(
        physical_drc_risk=score,
        static_ir_drop_risk=score,
        dynamic_ir_drop_risk=score,
        confidence=confidence,
    )


def _report(result, trial_id, stem):
    path = result.run_dir / "trials" / trial_id / "risk_reports" / f"{stem}.json"
    return RiskReport.model_validate_json(path.read_text(encoding="utf-8"))


def _stage_executed(execution, stage_id):
    return any(key.endswith(f"/{stage_id}") for key in execution.orchestrator.stage_execution_counts)


def test_shadow_high_risk_preserves_full_flow_and_separates_timing_drv(
    basic_design, run_config, contract, action_templates, tmp_path
):
    design = _design_with_risk(basic_design, candidate=_vector(0.95))
    result = engine_for(design, contract, run_config, action_templates, basic_truth(), tmp_path).run(["default"])
    execution = result.executions[0]
    assert execution.record.status == TrialStatus.ACCEPTED
    assert execution.signoff is not None and execution.signoff.complete
    candidate = _report(result, execution.record.trial_id, "candidate")
    post_route = _report(result, execution.record.trial_id, "post_route")
    assert candidate.decision == post_route.decision == "stop"
    assert not candidate.enforced and not post_route.enforced
    assert {item.domain for item in candidate.assessments} == DOMAINS
    assert "timing_drv" not in candidate.model_dump_json()
    assert set(design.capabilities.fix_eco_drc_types) == {
        "max_transition", "max_capacitance", "max_fanout"
    }


def test_enforce_candidate_high_risk_stops_before_remote_submission_without_receipt(
    basic_design, run_config, contract, action_templates, tmp_path
):
    config = config_with(run_config, risk={"mode": "enforce"})
    design = _design_with_risk(basic_design, candidate=_vector(0.95))
    result = engine_for(design, contract, config, action_templates, basic_truth(), tmp_path).run(["default"])
    execution = result.executions[0]
    record = execution.record
    assert record.status == TrialStatus.STOPPED
    assert record.censored and record.rollback_complete
    assert record.signoff_ref is None and record.verdict is None
    assert execution.receipt is None and execution.signoff is None and execution.error is None
    assert execution.orchestrator.submit_count == 0
    assert execution.implementation.apply_execution_count == 0
    assert not (result.run_dir / "trials" / record.trial_id / "execution_receipt.json").exists()
    report = _report(result, record.trial_id, "candidate")
    assert report.enforced and report.gate == "after_dmsa_l2"
    assert report.signoff_required
    assert record.decision_history[-1].reason.startswith("drc_ir_risk_gate:physical_drc")


def test_enforce_post_route_high_risk_stops_before_extraction(
    basic_design, run_config, contract, action_templates, tmp_path
):
    config = config_with(run_config, risk={"mode": "enforce"}, run={"stopping_mode": "off"})
    design = _design_with_risk(
        basic_design,
        candidate=_vector(0.1),
        post_route=RiskFeatureVector(physical_drc_risk=0.95, confidence=0.95),
    )
    result = engine_for(design, contract, config, action_templates, basic_truth(), tmp_path).run(["default"])
    execution = result.executions[0]
    assert execution.record.status == TrialStatus.STOPPED
    assert execution.record.censored and execution.receipt.complete is False
    assert execution.receipt.actual_usage["stages_completed"] == 3.0
    assert _stage_executed(execution, "route")
    assert not _stage_executed(execution, "extract")
    assert not _stage_executed(execution, "signoff")
    report = _report(result, execution.record.trial_id, "post_route")
    assert report.enforced and report.gate == "after_route"
    physical = next(item for item in report.assessments if item.domain == "physical_drc")
    assert physical.decision == "stop"
    assert not _report(result, execution.record.trial_id, "candidate").enforced


def test_post_route_observed_physical_drc_uses_risk_gate_not_timing_drv(
    basic_design, run_config, contract, action_templates, tmp_path
):
    config = config_with(run_config, risk={"mode": "enforce"}, run={"stopping_mode": "off"})
    design = _design_with_risk(basic_design, candidate=_vector(0.1))
    truth = basic_truth()
    truth.checkpoint_side_effects["after_route"] = QoRSideEffects(new_drc_violations=2)
    result = engine_for(design, contract, config, action_templates, truth, tmp_path).run(["default"])
    execution = result.executions[0]
    assert execution.record.status == TrialStatus.STOPPED
    assert not _stage_executed(execution, "extract")
    report = _report(result, execution.record.trial_id, "post_route")
    physical = next(item for item in report.assessments if item.domain == "physical_drc")
    assert physical.observed_violation_count == 2
    assert "physical DRC" in " ".join(physical.reasons)
    assert "timing_drv" not in report.model_dump_json()


def test_low_confidence_abstains_and_still_runs_complete_signoff(
    basic_design, run_config, contract, action_templates, tmp_path
):
    config = config_with(run_config, risk={"mode": "enforce"})
    design = _design_with_risk(
        basic_design,
        candidate=_vector(0.99, confidence=0.2),
        post_route=_vector(0.99, confidence=0.2),
    )
    result = engine_for(design, contract, config, action_templates, basic_truth(), tmp_path).run(["default"])
    execution = result.executions[0]
    assert execution.record.status == TrialStatus.ACCEPTED
    assert execution.signoff is not None and execution.signoff.complete
    assert _stage_executed(execution, "extract") and _stage_executed(execution, "signoff")
    for stem in ("candidate", "post_route"):
        report = _report(result, execution.record.trial_id, stem)
        assert report.decision == "abstain" and not report.enforced
        assert {item.decision for item in report.assessments} == {"abstain"}


def test_continue_decision_never_skips_extraction_or_signoff(
    basic_design, run_config, contract, action_templates, tmp_path
):
    config = config_with(run_config, risk={"mode": "enforce"})
    design = _design_with_risk(basic_design, candidate=_vector(0.05))
    result = engine_for(design, contract, config, action_templates, basic_truth(), tmp_path).run(["default"])
    execution = result.executions[0]
    assert execution.record.status == TrialStatus.ACCEPTED
    assert execution.signoff is not None and execution.receipt.complete
    assert _stage_executed(execution, "extract") and _stage_executed(execution, "signoff")
    assert _report(result, execution.record.trial_id, "candidate").decision == "continue"
    assert _report(result, execution.record.trial_id, "post_route").decision == "continue"


def test_off_disables_all_risk_reports_without_changing_flow(
    basic_design, run_config, contract, action_templates, tmp_path
):
    config = config_with(run_config, risk={"mode": "off"})
    design = _design_with_risk(basic_design, candidate=_vector(0.99))
    result = engine_for(design, contract, config, action_templates, basic_truth(), tmp_path).run(["default"])
    execution = result.executions[0]
    assert execution.record.status == TrialStatus.ACCEPTED
    assert not (result.run_dir / "trials" / execution.record.trial_id / "risk_reports").exists()
    assert not any(key.startswith("risk_") for key in execution.record.model_versions)


def test_post_route_gate_can_be_disabled_independently(
    basic_design, run_config, contract, action_templates, tmp_path
):
    config = config_with(run_config, risk={"post_route_enabled": False})
    design = _design_with_risk(basic_design, candidate=_vector(0.95))
    result = engine_for(design, contract, config, action_templates, basic_truth(), tmp_path).run(["default"])
    execution = result.executions[0]
    assert execution.record.status == TrialStatus.ACCEPTED
    assert _report(result, execution.record.trial_id, "candidate").decision == "stop"
    assert not (result.run_dir / "trials" / execution.record.trial_id / "risk_reports" / "post_route.json").exists()
    events = read_jsonl(result.run_dir / "events.jsonl")
    assert sum(event["event_type"] == "risk_gate_evaluated" for event in events) == 1


def test_rescue_reenters_candidate_risk_gate(
    basic_design, run_config, contract, action_templates, tmp_path
):
    design = _design_with_risk(basic_design, candidate=_vector(0.05))
    truth = basic_truth()
    truth.hidden_signoff_slacks["ep_001"]["func_ss"].setup = -12.0
    truth.rescue_residual_ps = 20.0
    truth.rescue_signoff_gain_ps = 25.0
    result = engine_for(design, contract, run_config, action_templates, truth, tmp_path).run(["default"])
    execution = result.executions[0]
    assert execution.record.status == TrialStatus.ACCEPTED
    assert execution.record.rescue_flows_used == 1
    rescue_report = _report(result, execution.record.trial_id, "candidate_rescue_1")
    assert rescue_report.gate == "after_dmsa_l2" and rescue_report.attempt == 1
    events = read_jsonl(result.run_dir / "events.jsonl")
    risk_events = [event for event in events if event["event_type"] == "risk_gate_evaluated"]
    assert len(risk_events) == 3


def test_after_route_checkpoint_resume_reevaluates_shadow_risk_without_repeating_apply(
    basic_design, run_config, contract, action_templates, tmp_path
):
    config = config_with(run_config, run={"stopping_mode": "off"})
    design = _design_with_risk(
        basic_design,
        candidate=_vector(0.1),
        post_route=RiskFeatureVector(physical_drc_risk=0.95, confidence=0.95),
    )
    truth = basic_truth()
    truth.crash_at_checkpoint = "after_extraction"
    plan = build_repair_plan(design, contract, config, action_templates)
    with pytest.raises(SimulatedCrashError):
        engine_for(design, contract, config, action_templates, truth, tmp_path).run(["default"])
    run_dir = tmp_path / plan.run_id
    journal = RunJournal.model_validate_json((run_dir / "journal.json").read_text(encoding="utf-8"))
    assert JournalStore(run_dir).recover(journal).can_resume

    result = engine_for(design, contract, config, action_templates, basic_truth(), tmp_path).run(
        ["default"], resume=True
    )
    execution = result.executions[0]
    assert execution.record.status == TrialStatus.ACCEPTED
    assert execution.receipt.actual_usage["apply_executions"] == 0.0
    assert _stage_executed(execution, "extract") and _stage_executed(execution, "signoff")
    report = _report(result, execution.record.trial_id, "post_route")
    assert report.decision == "stop" and not report.enforced
    events = read_jsonl(run_dir / "events.jsonl")
    assert any(event["event_type"] == "checkpoint_restored" for event in events)
    restored_risks = [
        event for event in events
        if event["event_type"] == "risk_gate_evaluated"
        and event["payload"]["gate"] == "after_route"
    ]
    assert len(restored_risks) == 2
