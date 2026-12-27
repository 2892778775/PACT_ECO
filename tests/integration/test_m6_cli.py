from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

from tests.m2_helpers import basic_truth, engine_for


def _cli(root: Path, *args: str, cwd: Path | None = None):
    env = {
        key: value for key, value in os.environ.items()
        if not key.startswith(("COV_CORE_", "COVERAGE_"))
    }
    env["PYTHONPATH"] = str(root / "src")
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, "-m", "pact_eco.cli", *args], cwd=cwd or root,
        env=env, text=True, encoding="utf-8", capture_output=True, check=False,
    )


def _run(project_root, basic_design, contract, run_config, action_templates, tmp_path):
    return engine_for(
        basic_design, contract, run_config, action_templates, basic_truth(), tmp_path, "local_mock"
    ).run(["default"])


def test_m6_replay_cli_supports_history_trace_and_run(
    project_root, basic_design, contract, run_config, action_templates, tmp_path
):
    executed = _run(project_root, basic_design, contract, run_config, action_templates, tmp_path)
    for source, flag in [
        (project_root / "fixtures/history_seed.jsonl", "--history"),
        (project_root / "fixtures/mock_isf_trace.jsonl", "--trace"),
        (executed.run_dir, "--run"),
    ]:
        output = tmp_path / f"replay_{flag[2:]}.json"
        result = _cli(project_root, "replay", flag, str(source), "--output", str(output))
        assert result.returncode == 0, result.stderr
        report = json.loads(result.stdout)
        assert report["synthetic"] is True
        assert report["read_only"] is True
        assert report["input_hash"]
        assert output.read_bytes()
        if flag == "--trace":
            assert report["trace"]["jobs_submitted"] == 0
        else:
            assert report["trace"] == {}


def test_m6_policy_cli_enforces_canary_result_and_preserves_old_pin(
    project_root, basic_design, contract, run_config, action_templates, tmp_path
):
    executed = _run(project_root, basic_design, contract, run_config, action_templates, tmp_path)
    registry = tmp_path / "registry"
    pack = project_root / "configs/policy_packs/local-buffer-calibration-v3/pack.yaml"
    activated = _cli(project_root, "policy", "activate", str(pack), "--mode", "canary", "--registry", str(registry))
    assert activated.returncode == 0, activated.stderr
    trial_id = executed.summary.accepted_trial_id
    assert trial_id is not None
    pinned = _cli(project_root, "policy", "pin", "--trial", trial_id, "--registry", str(registry))
    assert pinned.returncode == 0, pinned.stderr
    old_pin = json.loads(pinned.stdout)
    assert old_pin["canary"] is True

    rejected = _cli(
        project_root, "policy", "promote", "local-buffer-calibration-v3",
        "--after-canary", "--registry", str(registry),
    )
    assert rejected.returncode == 2
    assert json.loads(rejected.stderr)["error_code"] == "PACT-UPGRADE-210"

    promoted = _cli(
        project_root, "policy", "promote", "local-buffer-calibration-v3",
        "--after-canary", "--run", str(executed.run_dir), "--registry", str(registry),
    )
    assert promoted.returncode == 0, promoted.stderr
    assert json.loads(promoted.stdout)["active_pack"] == "local-buffer-calibration-v3@3.0.0"
    rolled_back = _cli(project_root, "policy", "rollback", "--to", "1.0.0", "--registry", str(registry))
    assert rolled_back.returncode == 0, rolled_back.stderr
    assert json.loads(rolled_back.stdout)["active_pack"] == "builtin-v1@1.0.0"
    repeated = _cli(project_root, "policy", "pin", "--trial", trial_id, "--registry", str(registry))
    assert json.loads(repeated.stdout) == old_pin


def test_m6_gc_support_bundle_and_isf_capability_cli(
    project_root, basic_design, contract, run_config, action_templates, tmp_path
):
    executed = _run(project_root, basic_design, contract, run_config, action_templates, tmp_path)
    scratch = executed.run_dir / "scratch/old.tmp"
    scratch.parent.mkdir()
    scratch.write_bytes(b"temporary")
    os.utime(scratch, (1, 1))
    preview = _cli(project_root, "gc", "--run", str(executed.run_dir))
    assert preview.returncode == 0, preview.stderr
    assert json.loads(preview.stdout)["dry_run"] is True
    assert scratch.exists()

    sensitive_text = "=".join(("api_key", "do-not-export"))
    (executed.run_dir / "operator.log").write_text(sensitive_text, encoding="utf-8")
    bundle = tmp_path / "support.zip"
    created = _cli(
        project_root, "support-bundle", "--run", str(executed.run_dir), "--out", str(bundle), "--max-mb", "1"
    )
    assert created.returncode == 0, created.stderr
    bundle_result = json.loads(created.stdout)
    assert bundle_result["private_included"] is False
    assert bundle_result["raw_database_included"] is False
    with zipfile.ZipFile(bundle) as archive:
        assert "private/mock_truth.json" not in archive.namelist()
        assert "support_bundle_manifest.json" in archive.namelist()
        assert "do-not-export" not in archive.read("operator.log").decode("utf-8")
    assert (executed.run_dir / "private/mock_truth.json").exists()

    missing = _cli(project_root, "orchestrator", "doctor", "--backend", "isf")
    assert missing.returncode == 3
    diagnostic = json.loads(missing.stderr)
    assert diagnostic["error_code"] == "PACT-CAP-004"
    assert diagnostic["evidence"]["missing_capabilities"]
    assert diagnostic["impact"]["real_job_submitted"] is False
