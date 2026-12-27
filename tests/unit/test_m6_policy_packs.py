from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from pact_eco.errors import ConfigError
from pact_eco.models.policy import PolicyPack
from pact_eco.policy_center import PolicyPackManager, policy_checksum
from pact_eco.planner.portfolio import build_repair_plan


def pack_at(project_root: Path):
    root = project_root / "configs/policy_packs/local-buffer-calibration-v3"
    return root, PolicyPack.model_validate(yaml.safe_load((root / "pack.yaml").read_text(encoding="utf-8")))


def test_g30_shadow_and_canary_pin_only_new_trials(project_root, tmp_path):
    source, pack = pack_at(project_root)
    manager = PolicyPackManager(tmp_path / "registry")
    old = manager.pin_for_trial("trial_old")
    assert old.active_pack == "builtin-v1@1.0.0"
    manager.activate(pack, source, mode="shadow")
    shadow = manager.pin_for_trial("trial_shadow")
    assert shadow.active_pack == old.active_pack
    assert shadow.shadow_pack == "local-buffer-calibration-v3@3.0.0"
    promoted = manager.promote(pack.pack_id)
    assert promoted["active_pack"] == shadow.shadow_pack
    assert manager.pin_for_trial("trial_old") == old
    assert manager.pin_for_trial("trial_after_promote").active_pack == shadow.shadow_pack

    canary = PolicyPackManager(tmp_path / "canary")
    canary.activate(pack, source, mode="canary")
    assigned = canary.pin_for_trial("trial_canary")
    waiting = canary.pin_for_trial("trial_waiting")
    assert assigned.canary and assigned.active_pack == shadow.shadow_pack
    assert not waiting.canary and waiting.active_pack == old.active_pack
    with pytest.raises(ConfigError, match="configured number"):
        canary.promote(pack.pack_id, after_canary=True)
    canary.record_canary(assigned.trial_id, {"closure_at_1": True, "residual_mae_ps": 1.25})
    canary.promote(pack.pack_id, after_canary=True)
    assert canary.pin_for_trial("trial_canary") == assigned


def test_g31_rollback_preserves_pins_and_immutable_content(project_root, tmp_path):
    source, pack = pack_at(project_root)
    manager = PolicyPackManager(tmp_path / "registry")
    manager.activate(pack, source, mode="shadow")
    manager.promote(pack.pack_id)
    pinned = manager.pin_for_trial("trial_v3")
    result = manager.rollback("1.0.0")
    assert result["active_pack"] == "builtin-v1@1.0.0"
    assert manager.pin_for_trial("trial_v3") == pinned
    assert manager.pin_for_trial("trial_new").active_pack == "builtin-v1@1.0.0"
    stored = tmp_path / "registry/packs/local-buffer-calibration-v3/3.0.0/bundle/templates.yaml"
    assert stored.read_bytes() == (source / "templates.yaml").read_bytes()


def test_g36_checksum_compatibility_and_network_refusal(project_root, tmp_path):
    source, pack = pack_at(project_root)
    manager = PolicyPackManager(tmp_path / "registry")
    assert manager.check(pack, source)["network_requests"] == 0
    changed = tmp_path / "pack"
    changed.mkdir()
    for file in source.iterdir():
        if file.name != "pack.yaml":
            changed.joinpath(file.name).write_bytes(file.read_bytes())
    changed.joinpath("templates.yaml").write_text("synthetic: true\nchanged: true\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="checksum"):
        manager.check(pack, changed)

    networked = pack.model_copy(update={"contents": {"action_templates": "https://example.invalid/pack.yaml"}})
    with pytest.raises(ConfigError, match="Network PolicyPack content is refused") as error:
        manager.check(networked, source)
    assert error.value.diagnostic.error_code == "PACT-CAP-201"
    assert error.value.diagnostic.impact["network_requests"] == 0

    incompatible = pack.model_copy(update={"min_platform_version": "9.0.0"})
    with pytest.raises(ConfigError, match="incompatible"):
        manager.check(incompatible, source)


def test_policy_external_binding_reaches_actual_plan_trial_identity(
    project_root, basic_design, contract, run_config, action_templates, tmp_path
):
    source, pack = pack_at(project_root)
    manager = PolicyPackManager(tmp_path / "external_binding")
    manager.activate(pack, source, mode="canary")
    bound, versions = manager.bind_config(run_config, "trial_external")
    plan = build_repair_plan(
        basic_design, contract, bound, action_templates, template_name="default",
        identity=("run_external", "trial_external", "plan_external"),
    )
    assert plan.trial_id == "trial_external"
    assert plan.model_versions["policy_pack"] == "local-buffer-calibration-v3@3.0.0"
    assert versions["policy_pack"] == plan.model_versions["policy_pack"]
    assert manager.pin_for_trial(plan.trial_id).canary is True
    assert run_config.upgrades.active_policy_pack == "builtin-v1"
