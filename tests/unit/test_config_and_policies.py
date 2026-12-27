from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from pact_eco.errors import ConfigError
from pact_eco.models.config import ResourcePolicy, RunConfig
from pact_eco.models.events import DiagnosticReport
from pact_eco.models.policy import EngineerOverride, PolicyPack
from pact_eco.overrides.validator import validate_override_active, validate_policy_pack


def test_default_config_is_strict_and_network_disabled(run_config):
    assert run_config.run.execution_backend == "local_mock"
    assert run_config.upgrades.allow_network is False
    assert run_config.run.parallel_slots <= run_config.resources.max_parallel_trials
    raw = run_config.model_dump(mode="python")
    raw["unknown_setting"] = True
    with pytest.raises(ValidationError):
        RunConfig.model_validate(raw)
    missing = run_config.model_dump(mode="python")
    del missing["resources"]["max_wall_minutes"]
    with pytest.raises(ValidationError):
        RunConfig.model_validate(missing)


@pytest.mark.parametrize("bad_value", [None, "unlimited", float("inf"), float("nan"), 0.0, -1.0])
def test_g22_non_finite_or_unlimited_resource_limit_rejected(run_config, bad_value):
    raw = run_config.resources.model_dump(mode="python")
    raw["max_run_disk_gb"] = bad_value
    with pytest.raises(ValidationError):
        ResourcePolicy.model_validate(raw)


def test_g22_invalid_profile_and_parallel_limit_rejected(run_config):
    raw = run_config.resources.model_dump(mode="python")
    raw["profile"] = "unbounded"
    with pytest.raises(ValidationError):
        ResourcePolicy.model_validate(raw)
    config = run_config.model_dump(mode="python")
    config["run"]["parallel_slots"] = config["resources"]["max_parallel_trials"] + 1
    with pytest.raises(ValidationError):
        RunConfig.model_validate(config)


def _override(scope_type="region"):
    now = datetime.now(timezone.utc)
    scope = {"type": scope_type}
    if scope_type == "region":
        scope["region_id"] = "R7"
    return EngineerOverride(
        override_id="ovr_test_001",
        author="engineer_a",
        reason="Synthetic residual evidence requires a guardband.",
        evidence=["trial_001"],
        scope=scope,
        effect={
            "type": "residual_bias",
            "action_types": ["buffer_insertion"],
            "setup_optimism_bias_ps": 18.0,
            "additional_guardband_ps": 10.0,
            "increase_uncertainty_pct": 25.0,
        },
        application={
            "mode": "new_candidates_and_recheck_active_plan",
            "require_l2_recheck": True,
            "expires_at": now + timedelta(days=1),
            "max_uses": 20,
        },
        approval={"status": "approved", "approver": "lead_b"},
    )


def test_override_scope_ttl_and_active_plan_recheck():
    override = _override()
    validate_override_active(override, datetime.now(timezone.utc))
    with pytest.raises(ValidationError):
        _override("trial")
    raw = override.model_dump(mode="python")
    raw["application"]["require_l2_recheck"] = False
    with pytest.raises(ValidationError):
        EngineerOverride.model_validate(raw)
    validate_override_active(override, override.application.expires_at - timedelta(seconds=1))
    with pytest.raises(ConfigError):
        validate_override_active(override, override.application.expires_at)


def _policy_pack():
    return PolicyPack(
        pack_id="local-buffer-calibration-v3",
        pack_version="3.0.0",
        min_platform_version="2.1.0",
        checksum="a" * 64,
        parent_version="2.0.0",
        contents={"action_templates": "templates.yaml"},
        compatibility={"contract_schema": "2.0+", "requires_capabilities": []},
        rollout={"mode": "shadow", "apply_to": "new_trials_only", "canary_trials": 1},
        rollback_to="2.0.0",
    )


def test_policy_pack_compatibility_and_canary_validation():
    pack = _policy_pack()
    validate_policy_pack(pack, platform_version="2.2.0", available_capabilities=set())
    raw = pack.model_dump(mode="python")
    raw["min_platform_version"] = "99.0.0"
    with pytest.raises(ConfigError):
        validate_policy_pack(PolicyPack.model_validate(raw), platform_version="2.2.0")
    raw = pack.model_dump(mode="python")
    raw["rollout"]["mode"] = "canary"
    raw["rollout"]["canary_trials"] = 0
    with pytest.raises(ValidationError):
        PolicyPack.model_validate(raw)


def test_stable_diagnostic_error_code():
    report = DiagnosticReport(
        error_code="PACT-RESOURCE-003",
        summary="Synthetic disk guardrail stopped new trials.",
        owner="user",
    )
    assert report.error_code == "PACT-RESOURCE-003"
    with pytest.raises(ValidationError):
        DiagnosticReport(error_code="DISK_FULL", summary="bad", owner="user")
