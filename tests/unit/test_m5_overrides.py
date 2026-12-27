from __future__ import annotations

from datetime import timedelta

import pytest

from pact_eco.errors import ConfigError
from pact_eco.history.store import open_trial_store
from pact_eco.history.warm_start import WarmStartService
from pact_eco.models.action import ActionType
from pact_eco.models.policy import EngineerOverride
from pact_eco.overrides.manager import OverrideManager
from pact_eco.planner.portfolio import build_repair_plan
from pact_eco.utils.jsonl import read_jsonl
from tests.m5_helpers import NOW, history_config


def make_override(design, **updates):
    values = {
        "schema_version": "2.2",
        "override_id": "ovr_m5_001",
        "author": "engineer",
        "reason": "Reviewed synthetic residual evidence",
        "evidence": ["synthetic-signoff-review"],
        "scope": {"type": "design", "design_id": design.design_id},
        "effect": {
            "type": "residual_bias",
            "action_types": ["vt_swap"],
            "setup_optimism_bias_ps": 12.0,
            "additional_guardband_ps": 3.0,
            "increase_uncertainty_pct": 20.0,
        },
        "application": {
            "mode": "new_candidates_and_recheck_active_plan",
            "require_l2_recheck": True,
            "expires_at": NOW + timedelta(days=36500),
            "max_uses": 1,
        },
        "approval": {"status": "approved", "approver": "lead"},
    }
    values.update(updates)
    return EngineerOverride.model_validate(values)


def vt(plan):
    return next(action for action in plan.candidate_actions if action.action_type == ActionType.VT_SWAP)


def test_g27_dry_run_apply_active_recheck_and_action_mask(basic_design, run_config, contract, action_templates, tmp_path):
    config = history_config(run_config, tmp_path)
    manager = OverrideManager(config.history.override_dir)
    baseline = build_repair_plan(basic_design, contract, config, action_templates)
    override = make_override(basic_design)

    preview = manager.dry_run(override, plan=baseline, design=basic_design, now=NOW)
    assert preview["affected_action_ids"]
    assert preview["use_count"] == 0
    assert not manager.overrides_path.exists()

    applied = manager.apply(override, now=NOW)
    assert applied["use_count"] == 1
    rechecked = build_repair_plan(
        basic_design, contract, config, action_templates,
        identity=(baseline.run_id, baseline.trial_id, baseline.plan_id),
    )
    assert rechecked.plan_id == baseline.plan_id
    assert rechecked.combined_l2 is not None
    assert vt(rechecked).predicted_effects["func_ss"]["setup"] == pytest.approx(
        vt(baseline).predicted_effects["func_ss"]["setup"] - 15.0
    )
    assert rechecked.warm_start.override_ids == [override.override_id]

    mask_dir = tmp_path / "mask"
    mask_config = history_config(run_config, mask_dir)
    mask = make_override(
        basic_design,
        override_id="ovr_mask",
        effect={"type": "action_mask", "action_types": ["vt_swap"]},
        application={
            "mode": "new_candidates_only", "require_l2_recheck": True,
            "expires_at": NOW + timedelta(days=36500), "max_uses": 1,
        },
    )
    OverrideManager(mask_dir / "overrides").apply(mask, now=NOW)
    masked = build_repair_plan(basic_design, contract, mask_config, action_templates)
    assert all(action.action_type != ActionType.VT_SWAP for action in masked.candidate_actions)
    assert any("excluded by approved EngineerOverride" in reason for reason in masked.abstain_reasons)


def test_g29_revoke_expiry_and_audit(basic_design, run_config, contract, tmp_path):
    config = history_config(run_config, tmp_path)
    manager = OverrideManager(config.history.override_dir)
    override = make_override(basic_design)
    manager.apply(override, now=NOW)
    manager.revoke(override.override_id, now=NOW)
    service = WarmStartService(design=basic_design, contract=contract, config=config, now=NOW)
    assert service.load().overrides == []
    with pytest.raises(ConfigError, match="expired or revoked"):
        manager.apply(override, now=NOW)

    expired = make_override(basic_design, override_id="ovr_expired")
    expired = expired.model_copy(update={
        "application": expired.application.model_copy(update={"expires_at": NOW - timedelta(seconds=1)})
    })
    with pytest.raises(ConfigError, match="expired or revoked"):
        manager.validate(expired, now=NOW)
    events = [item["event"] for item in read_jsonl(manager.audit_path)]
    assert events == ["applied", "revoked"]


def test_g28_refuses_hard_contract_relaxation(basic_design):
    negative = make_override(basic_design, override_id="ovr_negative")
    negative = negative.model_copy(update={
        "effect": negative.effect.model_copy(update={"setup_optimism_bias_ps": -1.0})
    })
    with pytest.raises(ConfigError, match="Negative residual bias"):
        OverrideManager("unused").validate(negative, now=NOW)
    decision = make_override(basic_design, override_id="ovr_decision")
    decision = decision.model_copy(update={"effect": decision.effect.model_copy(update={"type": "decision"})})
    with pytest.raises(ConfigError, match="only residual_bias and action_mask"):
        OverrideManager("unused").validate(decision, now=NOW)


def test_design_local_calibration_does_not_leak(basic_design, run_config, contract, action_templates, tmp_path):
    config = history_config(run_config, tmp_path)
    manager = OverrideManager(config.history.override_dir)
    override = make_override(basic_design)
    manager.apply(override, now=NOW)
    calibration = manager.commit_calibration(override.override_id, now=NOW)
    manager.revoke(override.override_id, now=NOW)

    calibrated = WarmStartService(design=basic_design, contract=contract, config=config, now=NOW).load()
    assert [item.calibration_id for item in calibrated.calibrations] == [calibration.calibration_id]
    other = basic_design.model_copy(update={"design_id": "other_design"})
    isolated = WarmStartService(design=other, contract=contract, config=config, now=NOW).load()
    assert isolated.calibrations == []
    assert isolated.fingerprint != calibrated.fingerprint

    naive_expiry = make_override(basic_design, override_id="ovr_naive")
    naive_expiry = naive_expiry.model_copy(update={
        "application": naive_expiry.application.model_copy(update={
            "expires_at": (NOW + timedelta(days=1)).replace(tzinfo=None)
        })
    })
    OverrideManager(tmp_path / "naive").validate(naive_expiry, now=NOW)
    naive_now = WarmStartService(
        design=basic_design, contract=contract, config=config, now=NOW.replace(tzinfo=None)
    ).load()
    assert naive_now.now.tzinfo is not None
