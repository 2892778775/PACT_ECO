from __future__ import annotations

import json

import pytest

from pact_eco.errors import ResourceError
from pact_eco.models.trial import TrialStatus
from pact_eco.orchestration.mock_isf import MockISFAdapter
from pact_eco.planner.portfolio import build_repair_plan
from tests.m2_helpers import basic_truth, engine_for
from tests.m3_helpers import config_with


def test_g16_clean_incumbent_skips_low_value_pending_trials(basic_design, run_config, contract, action_templates, tmp_path):
    result = engine_for(basic_design, contract, run_config, action_templates, basic_truth(), tmp_path).run()
    assert result.summary.status == "SUCCEEDED"
    assert result.summary.planned_trial_count == 3
    assert len(result.executions) == 1
    assert result.summary.skipped_trial_count == 2
    assert "clean incumbent" in result.summary.stop_reason
    assert result.summary.active_lease_count == 0
    assert result.summary.orphan_job_count == 0


def test_g17_dynamic_portfolio_is_bounded_and_reproducible_without_incumbent(basic_design, run_config, contract, action_templates, tmp_path):
    truth = basic_truth()
    truth.hidden_signoff_slacks["ep_001"]["func_ss"].setup = -5.0
    first = engine_for(basic_design, contract, run_config, action_templates, truth, tmp_path / "first").run()
    second = engine_for(basic_design, contract, run_config, action_templates, truth, tmp_path / "second").run()
    assert first.summary.status == second.summary.status == "NO_CLEAN_INCUMBENT"
    assert len(first.executions) == len(second.executions) == run_config.run.max_trials
    assert first.summary.dynamic_trials_consumed == second.summary.dynamic_trials_consumed == 3
    assert first.summary.planned_trial_count == second.summary.planned_trial_count == 6
    assert first.summary.model_dump(mode="json") == second.summary.model_dump(mode="json")
    assert (first.run_dir / "events.jsonl").read_bytes() == (second.run_dir / "events.jsonl").read_bytes()
    assert (first.run_dir / "leases.json").read_bytes() == (second.run_dir / "leases.json").read_bytes()
    assert first.summary.active_lease_count == second.summary.active_lease_count == 0


def test_g26_license_unavailable_falls_back_before_implementation(basic_design, run_config, contract, action_templates, tmp_path):
    config = config_with(
        run_config,
        resources={"license_tokens": {"mock": 0}, "on_exhausted": "PLAN_ONLY_FALLBACK"},
    )
    result = engine_for(basic_design, contract, config, action_templates, basic_truth(), tmp_path).run()
    assert result.summary.status == "PLAN_ONLY"
    assert result.summary.total_trials_consumed == 0
    assert result.summary.degradation_count == 1
    assert result.summary.active_lease_count == 0
    assert all(execution.record.status == TrialStatus.ABSTAINED for execution in result.executions)
    assert all(execution.implementation is None for execution in result.executions)
    assert all(
        not (result.run_dir / "trials" / execution.record.trial_id / "signoff.json").exists()
        for execution in result.executions
    )


def test_g46_queue_timeout_releases_local_reservations(basic_design, run_config, contract, action_templates, tmp_path):
    config = config_with(run_config, run={"execution_backend": "mock_isf"})
    plan = build_repair_plan(basic_design, contract, config, action_templates)
    engine = engine_for(
        basic_design,
        contract,
        config,
        action_templates,
        basic_truth(),
        tmp_path,
        orchestrator_factory=lambda: MockISFAdapter(queue_timeout=True),
    )
    with pytest.raises(ResourceError) as error:
        engine.run(["default"])
    assert error.value.diagnostic.error_code == "PACT-RESOURCE-001"
    summary = json.loads((tmp_path / plan.run_id / "summary.json").read_text(encoding="utf-8"))
    assert summary["active_lease_count"] == 0
    assert summary["orphan_job_count"] == 0
    leases = json.loads((tmp_path / plan.run_id / "leases.json").read_text(encoding="utf-8"))
    assert leases["reconciliation"]["reconciliation_required"] is False


def test_g46_queue_delay_is_included_in_wall_time(basic_design, run_config, contract, action_templates, tmp_path):
    config = config_with(run_config, run={"execution_backend": "mock_isf"})
    result = engine_for(
        basic_design,
        contract,
        config,
        action_templates,
        basic_truth(),
        tmp_path,
        orchestrator_factory=lambda: MockISFAdapter(queue_delay_minutes=0.25),
    ).run(["default"])
    assert result.summary.queue_minutes == 0.25
    assert result.summary.wall_minutes == 0.75
    assert result.executions[0].receipt.actual_usage["queue_minutes"] == 0.25
    assert result.summary.active_lease_count == 0
