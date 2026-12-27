from __future__ import annotations

import json

import pytest

from pact_eco.adapters.mock_dmsa import load_design_manifest
from pact_eco.adapters.mock_implementation import MockImplementationAdapter
from pact_eco.adapters.mock_signoff import MockSignoffAdapter
from pact_eco.adapters.mock_truth import MockTruth, load_mock_truth
from pact_eco.artifacts.local_store import LocalArtifactStore
from pact_eco.errors import ToolExecutionError
from pact_eco.models.action import ActionType, ExecutionStatus
from pact_eco.models.qor import QoRSideEffects
from pact_eco.models.trial import TrialStatus
from pact_eco.planner.portfolio import build_repair_plan
from pact_eco.verifier.verifier import IndependentVerifier
from tests.conftest import ROOT
from tests.m2_helpers import basic_truth, engine_for


def test_checkpoints_release_information_progressively(basic_design, run_config, contract, action_templates):
    plan = build_repair_plan(basic_design, contract, run_config, action_templates)
    implementation = MockImplementationAdapter(plan.combined_l2, basic_truth(), plan.trial_id)
    job_id = implementation.apply(plan.change_set, "baseline")
    assert implementation.apply(plan.change_set, "baseline") == job_id
    assert implementation.apply_execution_count == 1
    observations = [implementation.observe_qor(job_id, "after_apply")]
    implementation.legalize(job_id)
    observations.append(implementation.observe_qor(job_id, "after_legalization"))
    implementation.route(job_id)
    observations.append(implementation.observe_qor(job_id, "after_route"))
    implementation.extract(job_id)
    observations.append(implementation.observe_qor(job_id, "after_extraction"))
    assert [obs.partial_qor["information_completion"] for obs in observations] == [0.25, 0.5, 0.75, 1.0]
    assert "hidden_signoff_slacks" not in json.dumps(observations[0].model_dump(mode="json"))
    assert observations[0].side_effects is None
    assert observations[-1].complete
    signoff = MockSignoffAdapter(basic_design, basic_truth()).run_full_signoff(
        implementation.get_db(job_id), contract
    )
    actions = implementation.get_action_fidelity(job_id)
    verdict = IndependentVerifier().verify(basic_design, contract, signoff, actions)
    assert verdict.verdict == "ACCEPT"
    assert signoff.synthetic and not hasattr(signoff, "verdict")


def test_g10_legalization_failure_rolls_back_and_records_fidelity(run_config, contract, action_templates, tmp_path):
    design = load_design_manifest(ROOT / "fixtures/design_physical_fail.yaml")
    truth = load_mock_truth(ROOT / "fixtures/design_physical_fail.yaml")
    plan = build_repair_plan(design, contract, run_config, action_templates)
    engine = engine_for(design, contract, run_config, action_templates, truth, tmp_path)
    with pytest.raises(ToolExecutionError) as error:
        engine.run()
    assert error.value.diagnostic.error_code == "PACT-TOOL-001"
    run_dir = tmp_path / plan.run_id
    from pact_eco.models.trial import TrialRecord

    record = TrialRecord.model_validate_json((run_dir / "trials" / plan.trial_id / "trial_record.json").read_text(encoding="utf-8"))
    assert record.status == TrialStatus.FAILED
    assert record.rollback_complete
    assert record.actual_actions[0].execution_status == ExecutionStatus.FAILED
    assert record.actual_actions[0].actual_execution_fields["failure"] == "no_legal_site"
    summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    assert summary["orphan_job_count"] == 0
    assert not (run_dir / "run.lock").exists()


def test_g18_predicted_clean_but_signoff_fails_rejects_and_preserves_baseline(basic_design, run_config, contract, action_templates, tmp_path):
    import hashlib

    truth = basic_truth()
    truth.hidden_signoff_slacks["ep_001"]["func_ss"].setup = -5.0
    plan = build_repair_plan(basic_design, contract, run_config, action_templates)
    assert plan.combined_l2.passed
    result = engine_for(basic_design, contract, run_config, action_templates, truth, tmp_path).run()
    record = result.executions[0].record
    assert result.summary.status == "NO_CLEAN_INCUMBENT"
    assert result.incumbent is None
    assert record.status == TrialStatus.REJECTED
    assert record.verdict.verdict == "REJECT"
    assert record.rollback_complete
    assert any("signoff" in reason for reason in record.verdict.reasons)
    baseline_bytes = (result.run_dir / "artifacts" / "baseline" / "baseline.json").read_bytes()
    assert hashlib.sha256(baseline_bytes).hexdigest() == result.summary.baseline_artifact_hash
    assert result.summary.orphan_job_count == 0


def test_signoff_power_violation_is_rejected(basic_design, run_config, contract, action_templates, tmp_path):
    truth = basic_truth()
    truth.signoff_side_effects = QoRSideEffects(total_power_increase_pct=99.0)
    result = engine_for(basic_design, contract, run_config, action_templates, truth, tmp_path).run()
    assert result.executions[0].record.status == TrialStatus.REJECTED
    assert any("power" in reason for reason in result.executions[0].record.verdict.reasons)


def test_cell_substitution_fidelity_is_explicit(basic_design, run_config, contract, action_templates, tmp_path):
    truth = basic_truth()
    truth.substitution_action_types = [ActionType.VT_SWAP]
    result = engine_for(basic_design, contract, run_config, action_templates, truth, tmp_path).run()
    action = result.executions[0].record.actual_actions[0]
    assert action.execution_status == ExecutionStatus.APPLIED_WITH_SUBSTITUTION
    assert action.actual_execution_fields["contract_compliant"] is True
    assert result.executions[0].record.status == TrialStatus.ACCEPTED
