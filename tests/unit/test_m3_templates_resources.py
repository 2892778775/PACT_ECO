from __future__ import annotations

import pytest

from pact_eco.errors import ConfigError, ResourceError
from pact_eco.models.action import ActionType
from pact_eco.models.trial import TrialStatus
from pact_eco.planner.templates import TEMPLATE_ORDER, get_trial_template
from pact_eco.resources.estimator import ResourceEstimator
from pact_eco.resources.leases import ResourceLeaseManager
from pact_eco.resources.retention import DiskRetentionManager
from tests.m2_helpers import basic_truth, engine_for
from tests.m3_helpers import config_with


def test_six_complementary_templates_are_feasible_and_distinct(basic_design, run_config, contract, action_templates):
    from pact_eco.planner.portfolio import build_repair_plan

    plans = [
        build_repair_plan(basic_design, contract, run_config, action_templates, template_name=name)
        for name in TEMPLATE_ORDER
    ]
    assert [plan.config_source for plan in plans] == list(TEMPLATE_ORDER)
    assert len({plan.trial_id for plan in plans}) == 6
    robust = plans[TEMPLATE_ORDER.index("robust")]
    assert robust.combined_l2.soft_budget_violations
    physical_config = get_trial_template("physical_safe")
    assert ActionType.BUFFER_INSERTION not in physical_config.allowed_methods
    assert physical_config.budgets.buffer_count == 0


def test_target_tolerance_feasibility_rejects_impossible_combination(run_config, contract):
    from pact_eco.models.trial import RescuePolicy, RuntimeBudget, TrialConfig

    template = get_trial_template("robust")
    trial = TrialConfig(
        trial_id="trial_infeasible",
        baseline_id="baseline",
        config_source="robust",
        seed=1,
        targets=template.targets,
        allowed_methods=["vt_swap"],
        rescue_policy=RescuePolicy(),
        runtime_budget=RuntimeBudget(max_wall_minutes=1.0, max_cpu_hours=1.0, max_dmsa_workers=1),
        model_versions={},
    )
    constrained = config_with(run_config, repair={"max_setup_hold_margin_ps": 1.0})
    with pytest.raises(ConfigError) as error:
        from pact_eco.planner.feasibility import validate_trial_feasibility
        validate_trial_feasibility(trial, contract, constrained)
    assert error.value.diagnostic.error_code == "PACT-CFG-010"


def test_g09_local_soft_target_miss_is_not_global_signoff_failure(basic_design, run_config, contract, action_templates, tmp_path):
    from pact_eco.planner.portfolio import build_repair_plan

    plan = build_repair_plan(basic_design, contract, run_config, action_templates, template_name="robust")
    assert plan.combined_l2.passed
    assert "local setup target missed" in plan.combined_l2.soft_budget_violations
    result = engine_for(basic_design, contract, run_config, action_templates, basic_truth(), tmp_path).run(["robust"])
    assert result.executions[0].record.status == TrialStatus.ACCEPTED
    assert result.summary.status == "SUCCEEDED"


def test_g21_startup_budget_rejection_has_actionable_degradation(basic_design, run_config, contract, action_templates, tmp_path):
    constrained = config_with(run_config, resources={"max_total_cpu_hours": 0.01})
    with pytest.raises(ResourceError) as error:
        engine_for(basic_design, contract, constrained, action_templates, basic_truth(), tmp_path).run()
    assert error.value.diagnostic.error_code == "PACT-RESOURCE-003"
    assert error.value.diagnostic.impact["run_started"] is False
    assert error.value.diagnostic.recommended_actions
    assert not list(tmp_path.iterdir())


def test_g25_disk_limit_preserves_protected_objects(run_config, tmp_path):
    protected_file = tmp_path / "baseline.json"
    protected_file.write_bytes(b"1234")
    policy = run_config.resources.model_copy(update={"max_run_disk_gb": 5.0 / (1024 ** 3)})
    manager = DiskRetentionManager(tmp_path, policy)
    with pytest.raises(ResourceError) as error:
        manager.ensure_capacity(2)
    assert error.value.diagnostic.error_code == "PACT-RESOURCE-005"
    assert "baseline" in error.value.diagnostic.evidence["protected_objects"]
    assert "incumbent" in error.value.diagnostic.evidence["protected_objects"]
    assert protected_file.read_bytes() == b"1234"


def test_g23_lease_heartbeat_release_and_reconciliation_are_idempotent(run_config):
    manager = ResourceLeaseManager("run_lease", run_config.resources, parallel_slots=2)
    shared = manager.acquire("run_shared", "implementation_license", "mock", 1)
    slot = manager.acquire("trial_a", "parallel_slot", "local_slot", 1, job_id="job_a")
    manager.heartbeat(slot.lease_id)
    manager.release(slot.lease_id)
    manager.release(slot.lease_id)
    manager.release(shared.lease_id)
    assert manager.active_lease_count == 0
    assert manager.reconcile()["reconciliation_required"] is False
    assert any(item["state"] == "released" for item in manager.snapshot())
