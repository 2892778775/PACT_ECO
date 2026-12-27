from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from typer.testing import CliRunner

from pact_eco.cli import app


def test_doctor_help_and_plan_explain(project_root, tmp_path):
    runner = CliRunner()
    help_result = runner.invoke(app, ["doctor", "--help"])
    assert help_result.exit_code == 0
    assert "manifest" in help_result.stdout
    doctor = runner.invoke(app, [
        "doctor", "--manifest", str(project_root / "fixtures/design_basic.yaml"), "--adapter", "mock"
    ])
    assert doctor.exit_code == 0, doctor.output
    assert json.loads(doctor.stdout)["real_eda_jobs"] == 0

    output = tmp_path / "plan.json"
    args = [
        "plan",
        "--manifest", str(project_root / "fixtures/design_basic.yaml"),
        "--config", str(project_root / "configs/default_run.yaml"),
        "--contract", str(project_root / "configs/default_contract.yaml"),
        "--templates", str(project_root / "configs/trial_templates.yaml"),
        "--output", str(output),
    ]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    summary = json.loads(result.stdout)
    assert summary["status"] == "planned"
    assert summary["synthetic"] is True
    first_bytes = output.read_bytes()
    repeat = runner.invoke(app, args)
    assert repeat.exit_code == 0
    assert output.read_bytes() == first_bytes

    explained = runner.invoke(app, ["explain", "--plan-file", str(output)])
    assert explained.exit_code == 0, explained.output
    explanation = json.loads(explained.stdout)
    assert explanation["plan_id"] == summary["plan_id"]
    assert explanation["explanation"]["action_summaries"]
    assert explanation["change_set_exported"] is True


def _run_cli(project_root: Path, *args: str):
    env = os.environ.copy()
    env["PYTHONPATH"] = str(project_root / "src")
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, "-m", "pact_eco.cli", *args],
        cwd=project_root,
        env=env,
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
    )


def test_unified_exit_codes_for_adapter_and_config(project_root, tmp_path):
    missing_adapter = _run_cli(
        project_root,
        "doctor",
        "--manifest", "fixtures/design_basic.yaml",
        "--adapter", "primetime",
    )
    assert missing_adapter.returncode == 3
    assert "PACT-CAP-001" in missing_adapter.stderr

    bad_config = tmp_path / "bad.yaml"
    bad_config.write_text("schema_version: '2.2'\nrun: {}\n", encoding="utf-8")
    invalid = _run_cli(
        project_root,
        "plan",
        "--manifest", "fixtures/design_basic.yaml",
        "--config", str(bad_config),
        "--contract", "configs/default_contract.yaml",
        "--templates", "configs/trial_templates.yaml",
    )
    assert invalid.returncode == 2
    diagnostic = json.loads(invalid.stderr)
    assert diagnostic["error_code"] == "PACT-CFG-001"
    assert diagnostic["evidence"]["errors"]
