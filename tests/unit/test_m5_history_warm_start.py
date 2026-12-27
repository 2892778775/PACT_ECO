from __future__ import annotations

from datetime import timedelta

import pytest

from pact_eco.history.store import open_trial_store
from pact_eco.history.warm_start import WarmStartService
from pact_eco.models.action import ActionType
from pact_eco.planner.portfolio import build_repair_plan
from tests.m5_helpers import NOW, history_config, residual_record


def _plan(design, contract, config, templates, name="default"):
    return build_repair_plan(design, contract, config, templates, template_name=name)


def _vt(plan):
    return next(action for action in plan.candidate_actions if action.action_type == ActionType.VT_SWAP)


@pytest.mark.parametrize("backend", ["jsonl", "sqlite"])
def test_trial_store_roundtrip_is_deterministic_and_idempotent(backend, basic_design, run_config, contract, tmp_path):
    config = history_config(run_config, tmp_path, backend=backend)
    store = open_trial_store(config)
    record = residual_record(basic_design, contract, config)
    assert store.append([record, record]) == 1
    assert store.append([record]) == 0
    loaded = store.load()
    assert len(loaded) == 1
    assert loaded[0].model_dump(mode="json") == record.model_dump(mode="json")


def test_g11_similar_history_changes_margin_and_initial_portfolio(basic_design, run_config, contract, action_templates, tmp_path):
    baseline_config = history_config(run_config, tmp_path / "baseline")
    baseline = _plan(basic_design, contract, baseline_config, action_templates)
    config = history_config(run_config, tmp_path)
    store = open_trial_store(config)
    store.append([
        residual_record(basic_design, contract, config, residual_id="res_prior_1", residual_ps=25.0),
        residual_record(basic_design, contract, config, residual_id="res_prior_2", residual_ps=30.0),
    ])
    warmed = _plan(basic_design, contract, config, action_templates)
    assert _vt(warmed).predicted_effects["func_ss"]["setup"] < _vt(baseline).predicted_effects["func_ss"]["setup"] - 20.0
    assert _vt(warmed).uncertainty_ps >= _vt(baseline).uncertainty_ps
    assert warmed.warm_start.source == "neighbor"
    assert warmed.warm_start.recommended_template == "robust"
    initial = WarmStartService(design=basic_design, contract=contract, config=config).load()
    assert initial.portfolio(config.planner.initial_templates)[0] == "robust"


def test_g12_unreliable_neighbor_falls_back_without_forcing_transfer(basic_design, run_config, contract, action_templates, tmp_path):
    config = history_config(run_config, tmp_path)
    record = residual_record(
        basic_design, contract, config,
        design_id="dissimilar_design", project_family="other_family", residual_ps=100.0,
        design_features={"violation_severity_ps": 10000.0, "endpoint_count": 1000.0, "physical_risk": 1.0},
    )
    open_trial_store(config).append([record])
    warmed = WarmStartService(design=basic_design, contract=contract, config=config).load()
    baseline = _plan(basic_design, contract, history_config(run_config, tmp_path / "baseline"), action_templates)
    estimate = warmed.margin_for(action=_vt(baseline), scenario="func_ss", check="setup")
    assert estimate.confidence < config.models.min_neighbor_confidence
    assert estimate.margin_ps < 1.0
    assert estimate.interval_scale > 1.0
    assert estimate.source == "global_default"
    assert warmed.summary().default_trial_required
    assert warmed.summary().recommended_template == "default"


def test_g13_current_design_residuals_shrink_neighbor_bias(basic_design, run_config, contract, action_templates, tmp_path):
    config = history_config(run_config, tmp_path)
    open_trial_store(config).append([
        residual_record(basic_design, contract, config, residual_id="res_neighbor", residual_ps=30.0),
        residual_record(basic_design, contract, config, residual_id="res_current_1", design_id=basic_design.design_id, residual_ps=5.0),
        residual_record(basic_design, contract, config, residual_id="res_current_2", design_id=basic_design.design_id, residual_ps=5.0),
    ])
    action = _vt(_plan(basic_design, contract, history_config(run_config, tmp_path / "baseline"), action_templates))
    neighbor_only = WarmStartService(
        design=basic_design, contract=contract, config=config, exclude_design=True
    ).load().margin_for(action=action, scenario="func_ss", check="setup")
    calibrated = WarmStartService(
        design=basic_design, contract=contract, config=config
    ).load().margin_for(action=action, scenario="func_ss", check="setup")
    assert calibrated.source == "current_design"
    assert calibrated.bias_ps < neighbor_only.bias_ps
    assert calibrated.margin_ps < neighbor_only.margin_ps


def test_g19_incompatible_history_is_hard_filtered(basic_design, run_config, contract, tmp_path):
    config = history_config(run_config, tmp_path)
    valid = residual_record(basic_design, contract, config, residual_id="res_valid", residual_ps=5.0)
    invalid = [
        valid.model_copy(update={"residual_id": "bad_metric", "metric_definitions_hash": "wrong", "residual_ps": 100.0}),
        valid.model_copy(update={"residual_id": "bad_scenario", "scenario_signature": "wrong", "residual_ps": 100.0}),
        valid.model_copy(update={"residual_id": "bad_units", "units": valid.units.model_copy(update={"time": "ns"}), "residual_ps": 100.0}),
        valid.model_copy(update={"residual_id": "bad_tool", "tool_version": "9.0.0", "compatible_tool_versions": ["9.0.0"], "residual_ps": 100.0}),
        valid.model_copy(update={"residual_id": "future", "recorded_at": NOW + timedelta(days=1), "residual_ps": 100.0}),
        valid.model_copy(update={"residual_id": "stale", "recorded_at": NOW - timedelta(days=config.history.max_age_days + 1), "residual_ps": 100.0}),
    ]
    open_trial_store(config).append([valid, *invalid])
    warmed = WarmStartService(design=basic_design, contract=contract, config=config, now=NOW).load()
    assert [record.residual_id for record in warmed.records] == ["res_valid"]


def test_leave_one_design_out_and_project_family_leakage_guards(basic_design, run_config, contract, tmp_path):
    config = history_config(run_config, tmp_path)
    open_trial_store(config).append([
        residual_record(basic_design, contract, config, residual_id="same_design", design_id=basic_design.design_id),
        residual_record(basic_design, contract, config, residual_id="same_family", design_id="other_design"),
        residual_record(basic_design, contract, config, residual_id="other_family", design_id="other_design_2", project_family="other_family"),
    ])
    loo = WarmStartService(design=basic_design, contract=contract, config=config, exclude_design=True).load()
    assert {record.design_id for record in loo.records} == {"other_design", "other_design_2"}
    family = WarmStartService(design=basic_design, contract=contract, config=config, exclude_project_family=True).load()
    assert [record.residual_id for record in family.records] == ["other_family"]
