from __future__ import annotations

import json

import yaml

from tests.integration.test_cli import _run_cli


def _write_config(project_root, tmp_path):
    raw = yaml.safe_load((project_root / "configs/default_run.yaml").read_text(encoding="utf-8"))
    raw["run"]["output_dir"] = str(tmp_path)
    path = tmp_path / "run.yaml"
    path.write_text(yaml.safe_dump(raw, sort_keys=True), encoding="utf-8")
    return path


def _args(project_root, config, manifest="fixtures/design_basic.yaml"):
    return (
        "--manifest", manifest,
        "--config", str(config),
        "--contract", str(project_root / "configs/default_contract.yaml"),
        "--templates", str(project_root / "configs/trial_templates.yaml"),
    )


def test_m2_run_verify_and_orchestrator_cli(project_root, tmp_path):
    config = _write_config(project_root, tmp_path)
    result = _run_cli(project_root, "run", *_args(project_root, config))
    assert result.returncode == 0, result.stderr
    summary = json.loads(result.stdout)
    assert summary["status"] == "SUCCEEDED"
    assert summary["orphan_job_count"] == 0
    run_dir = project_root / summary["run_dir"]
    verified = _run_cli(project_root, "verify", "--run", str(run_dir), "--trial", summary["trials"][0])
    assert verified.returncode == 0, verified.stderr
    assert json.loads(verified.stdout)["verdict"]["verdict"] == "ACCEPT"
    contract = _run_cli(project_root, "orchestrator", "contract-test", "--backend", "mock_isf")
    assert contract.returncode == 0
    assert json.loads(contract.stdout)["status"] == "passed"


def test_m2_reject_exit_code_and_rollback_cli(project_root, tmp_path):
    manifest_raw = yaml.safe_load((project_root / "fixtures/design_basic.yaml").read_text(encoding="utf-8"))
    manifest_raw["mock_truth"]["hidden_signoff_slacks"]["ep_001"]["func_ss"]["setup"] = -5.0
    manifest = tmp_path / "reject.yaml"
    manifest.write_text(yaml.safe_dump(manifest_raw, sort_keys=True), encoding="utf-8")
    config = _write_config(project_root, tmp_path)
    result = _run_cli(project_root, "run", *_args(project_root, config, str(manifest)))
    assert result.returncode == 4
    assert "PACT-VERIFY-001" in result.stderr
    summary = json.loads(result.stdout)
    run_dir = project_root / summary["run_dir"]
    rolled_back = _run_cli(project_root, "rollback", "--run", str(run_dir), "--trial", summary["trials"][0])
    assert rolled_back.returncode == 0, rolled_back.stderr
    assert json.loads(rolled_back.stdout)["rollback"]["baseline_preserved"]


def test_m2_recover_resume_and_diagnose_cli(project_root, tmp_path):
    manifest_raw = yaml.safe_load((project_root / "fixtures/design_basic.yaml").read_text(encoding="utf-8"))
    manifest_raw["mock_truth"]["crash_at_checkpoint"] = "after_legalization"
    manifest = tmp_path / "crash.yaml"
    manifest.write_text(yaml.safe_dump(manifest_raw, sort_keys=True), encoding="utf-8")
    config = _write_config(project_root, tmp_path)
    crashed = _run_cli(project_root, "run", *_args(project_root, config, str(manifest)))
    assert crashed.returncode == 1
    run_id = json.loads((tmp_path / "run_request.json").read_text(encoding="utf-8")) if False else None
    run_dirs = [path for path in tmp_path.iterdir() if path.is_dir() and path.name.startswith("run_")]
    assert len(run_dirs) == 1
    run_dir = run_dirs[0]
    diagnosed = _run_cli(project_root, "diagnose", "--run", str(run_dir))
    assert diagnosed.returncode == 0
    assert json.loads(diagnosed.stdout)["status"] == "diagnostic_found"
    recovered = _run_cli(project_root, "recover", "--run", str(run_dir), "--mode", "safe")
    assert recovered.returncode == 0, recovered.stderr
    private_path = run_dir / "private" / "mock_truth.json"
    private = json.loads(private_path.read_text(encoding="utf-8"))
    private["truth"]["crash_at_checkpoint"] = None
    private_path.write_text(json.dumps(private, indent=2, sort_keys=True), encoding="utf-8")
    resumed = _run_cli(project_root, "resume", "--run", str(run_dir), "--templates", str(project_root / "configs/trial_templates.yaml"))
    assert resumed.returncode == 0, resumed.stderr
    assert json.loads(resumed.stdout)["status"] == "SUCCEEDED"
