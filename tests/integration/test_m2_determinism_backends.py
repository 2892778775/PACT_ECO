from __future__ import annotations

import json

from pact_eco.adapters.mock_dmsa import load_design_manifest
from pact_eco.models.action import ActionType
from pact_eco.models.trial import TrialStatus
from pact_eco.runner import MockRunEngine
from tests.m2_helpers import basic_truth, engine_for


def test_g20_repeat_run_is_byte_reproducible_and_does_not_reapply(basic_design, run_config, contract, action_templates, tmp_path):
    engine = engine_for(basic_design, contract, run_config, action_templates, basic_truth(), tmp_path)
    first = engine.run()
    events = (first.run_dir / "events.jsonl").read_bytes()
    summary = first.summary.model_dump(mode="json")
    plan = first.executions[0].plan.model_dump(mode="json")
    second = engine.run()
    assert second.summary.model_dump(mode="json") == summary
    assert second.executions[0].plan.model_dump(mode="json") == plan
    assert (second.run_dir / "events.jsonl").read_bytes() == events
    assert first.executions[0].implementation.apply_execution_count == 1
    assert second.executions[0].implementation is None
    assert second.summary.orphan_job_count == 0


def test_parallel_and_serial_trial_results_are_deterministic(basic_design, run_config, contract, action_templates, tmp_path):
    serial = engine_for(basic_design, contract, run_config, action_templates, basic_truth(), tmp_path / "serial").run(
        ["default", "robust"], parallel=False
    )
    parallel = engine_for(basic_design, contract, run_config, action_templates, basic_truth(), tmp_path / "parallel").run(
        ["default", "robust"], parallel=True
    )
    assert len(serial.executions) == len(parallel.executions) == 2
    for left, right in zip(serial.executions, parallel.executions):
        assert left.record.model_dump(mode="json") == right.record.model_dump(mode="json")
        assert left.signoff.model_dump(mode="json") == right.signoff.model_dump(mode="json")
        assert left.receipt.actual_usage["apply_executions"] == 1.0
    assert parallel.summary.wall_minutes < serial.summary.wall_minutes
    assert parallel.summary.orphan_job_count == serial.summary.orphan_job_count == 0


def test_g40_local_mock_and_mock_isf_normalized_semantics_match(basic_design, run_config, contract, action_templates, tmp_path):
    local = engine_for(basic_design, contract, run_config, action_templates, basic_truth(), tmp_path / "local", "local_mock").run()
    remote = engine_for(basic_design, contract, run_config, action_templates, basic_truth(), tmp_path / "isf", "mock_isf").run()
    assert local.summary.status == remote.summary.status == "SUCCEEDED"
    assert local.metrics.normalized() == remote.metrics.normalized()
    for left, right in zip(local.executions, remote.executions):
        assert left.record.status == right.record.status == TrialStatus.ACCEPTED
        assert left.record.verdict.verdict == right.record.verdict.verdict == "ACCEPT"
        assert left.signoff.predicted_slacks == right.signoff.predicted_slacks
        assert left.signoff.timing == right.signoff.timing
        assert left.signoff.side_effects == right.signoff.side_effects
        assert [action.action_type for action in left.plan.actions] == [action.action_type for action in right.plan.actions]
    assert local.summary.real_license_count == remote.summary.real_license_count == 0


def test_g39_local_run_has_no_real_license_or_sensitive_interpreter_path(basic_design, run_config, contract, action_templates, tmp_path):
    result = engine_for(basic_design, contract, run_config, action_templates, basic_truth(), tmp_path).run()
    assert result.summary.real_license_count == 0
    for path in result.run_dir.rglob("*.json"):
        text = path.read_text(encoding="utf-8")
        assert "tianshou_env" not in text
        assert "D:\\Project\\anaconda" not in text
    assert result.summary.synthetic
    assert all(execution.record.synthetic for execution in result.executions)
