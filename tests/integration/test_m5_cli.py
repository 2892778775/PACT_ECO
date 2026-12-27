from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import yaml

from pact_eco.models.trial import RepairPlan
from tests.integration.test_cli import _run_cli
from tests.integration.test_m2_cli import _args, _write_config
from tests.unit.test_m5_overrides import make_override


def test_m5_review_override_recheck_revoke_and_calibrate_cli(project_root, tmp_path):
    config = _write_config(project_root, tmp_path)
    run = _run_cli(project_root, "run", *_args(project_root, config), "--template", "default")
    assert run.returncode == 0, run.stderr
    summary = json.loads(run.stdout)
    run_dir = project_root / summary["run_dir"]
    plan_path = next(run_dir.joinpath("plans").glob("plan_*.json"))
    original = RepairPlan.model_validate_json(plan_path.read_text(encoding="utf-8"))

    override = make_override(original)
    override = override.model_copy(update={
        "scope": override.scope.model_copy(update={"design_id": original.design_id}),
        "effect": override.effect.model_copy(update={
            "setup_optimism_bias_ps": 1.0, "additional_guardband_ps": 0.0,
            "increase_uncertainty_pct": 0.0,
        }),
        "application": override.application.model_copy(update={
            "expires_at": datetime.now(timezone.utc) + timedelta(days=1)
        }),
    })
    override_path = tmp_path / "override.yaml"
    override_path.write_text(yaml.safe_dump(override.model_dump(mode="json"), sort_keys=True), encoding="utf-8")
    override_dir = tmp_path / "overrides"
    active_args = (
        "--override-dir", str(override_dir), "--run", str(run_dir), "--plan", original.plan_id,
        "--templates", str(project_root / "configs/trial_templates.yaml"),
    )

    checked = _run_cli(project_root, "override", "check", str(override_path), "--override-dir", str(override_dir))
    assert checked.returncode == 0, checked.stderr
    assert json.loads(checked.stdout)["status"] == "valid"

    preview = _run_cli(project_root, "override", "apply", str(override_path), "--dry-run", *active_args)
    assert preview.returncode == 0, preview.stderr
    assert json.loads(preview.stdout)["affected_action_ids"]
    assert not override_dir.joinpath("overrides.jsonl").exists()

    applied = _run_cli(project_root, "override", "apply", str(override_path), *active_args)
    assert applied.returncode == 0, applied.stderr
    application = json.loads(applied.stdout)
    recheck = application["l2_recheck"]
    assert recheck["performed"] is True and recheck["l2_passed"] is not None
    rechecked_path = project_root / recheck["plan_path"]
    rechecked = RepairPlan.model_validate_json(rechecked_path.read_text(encoding="utf-8"))
    original_vt = next(a for a in original.candidate_actions if a.action_type.value == "vt_swap")
    rechecked_vt = next(a for a in rechecked.candidate_actions if a.action_type.value == "vt_swap")
    assert rechecked_vt.predicted_effects["func_ss"]["setup"] == original_vt.predicted_effects["func_ss"]["setup"] - 1.0

    reviewed = _run_cli(project_root, "review", "--run", str(run_dir), "--plan", original.plan_id)
    assert reviewed.returncode == 0, reviewed.stderr
    review = json.loads(reviewed.stdout)
    assert review["candidates"] and review["history_evidence"]["synthetic"] is True

    revoked = _run_cli(project_root, "override", "revoke", override.override_id, *active_args)
    assert revoked.returncode == 0, revoked.stderr
    assert json.loads(revoked.stdout)["l2_recheck"]["performed"] is True

    calibrated = _run_cli(
        project_root, "calibrate", "commit", "--from-override", override.override_id,
        "--scope", "design", "--override-dir", str(override_dir),
    )
    assert calibrated.returncode == 0, calibrated.stderr
    calibration = json.loads(calibrated.stdout)
    assert calibration["calibration"]["design_id"] == original.design_id
    assert calibration["global_model_changed"] is False


def test_m5_override_refusal_and_active_plan_arguments(project_root, tmp_path):
    override = make_override(type("Design", (), {"design_id": "synthetic_basic"})())
    override = override.model_copy(update={
        "effect": override.effect.model_copy(update={"setup_optimism_bias_ps": -2.0})
    })
    path = tmp_path / "negative.yaml"
    path.write_text(yaml.safe_dump(override.model_dump(mode="json"), sort_keys=True), encoding="utf-8")
    result = _run_cli(project_root, "override", "check", str(path), "--override-dir", str(tmp_path / "ovr"))
    assert result.returncode == 2
    assert "PACT-UPGRADE-103" in result.stderr
