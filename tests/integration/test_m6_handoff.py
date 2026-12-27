from __future__ import annotations

import ast
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from pact_eco.ops.handoff import HandoffExporter
from pact_eco.ops.security import residual_sensitive_patterns, residual_source_patterns


def _run(root: Path, *args: str):
    env = {
        key: value for key, value in os.environ.items()
        if not key.startswith(("COV_CORE_", "COVERAGE_"))
    }
    env["PYTHONPATH"] = str(root / "src")
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, *args], cwd=root, env=env,
        text=True, encoding="utf-8", capture_output=True, check=False,
    )


def test_g48_handoff_sensitive_scan_and_immutable_pack_bytes(project_root, tmp_path):
    output = tmp_path / "handoff"
    result = HandoffExporter(project_root).export(output)
    assert result["sensitive_data_included"] is False
    assert result["redaction_failure_count"] == 0
    assert result["synthetic"] is True
    report = json.loads((output / "handoff/handoff_report.json").read_text(encoding="utf-8"))
    assert report["file_count"] == result["file_count"] - 1
    for record in report["files"]:
        path = output / record["path"]
        text = path.read_text(encoding="utf-8")
        findings = residual_source_patterns(text) if path.suffix == ".py" else residual_sensitive_patterns(text)
        assert not findings, (record["path"], findings)
        if path.suffix == ".py":
            ast.parse(text, filename=record["path"])
        if record["path"] != "handoff/handoff_manifest.json":
            assert hashlib.sha256(path.read_bytes()).hexdigest() == record["sha256"]
    pack = "configs/policy_packs/local-buffer-calibration-v3/templates.yaml"
    assert (output / pack).read_bytes() == (project_root / pack).read_bytes()
    assert json.loads((output / "handoff/handoff_manifest.json").read_text(encoding="utf-8"))["code_commit_or_hash"] == result["code_hash"]


def test_g50_handoff_reproduces_tests_mock_run_and_shared_contract_in_new_directory(project_root, tmp_path):
    output = tmp_path / "relocation"
    HandoffExporter(project_root).export(output)
    regression = _run(output, "-m", "pytest", *[
        "tests/integration/test_cli.py",
        "tests/integration/test_m2_determinism_backends.py",
        "tests/unit/test_m6_policy_packs.py",
        "tests/integration/test_m7_mapping.py",
    ])
    assert regression.returncode == 0, regression.stdout + regression.stderr
    assert " passed in " in regression.stdout

    mock = _run(output, "-m", "pact_eco.cli", *[
        "run", "--manifest", "fixtures/design_basic.yaml",
        "--config", "configs/default_run.yaml",
        "--contract", "configs/default_contract.yaml",
        "--templates", "configs/trial_templates.yaml",
    ])
    assert mock.returncode == 0, mock.stdout + mock.stderr
    mock_result = json.loads(mock.stdout)
    assert mock_result["synthetic"] is True
    assert mock_result["status"] == "SUCCEEDED"
    assert mock_result["real_license_count"] == 0

    contract = _run(output, "-m", "pact_eco.cli", "orchestrator", "contract-test", "--backend", "mock_isf")
    assert contract.returncode == 0, contract.stdout + contract.stderr
    contract_result = json.loads(contract.stdout)
    assert contract_result["synthetic"] is True
    assert contract_result["status"] == "passed"
    assert contract_result["contract"]["status"] == "SUCCEEDED"
    assert contract_result["contract"]["receipt_complete"] is True
    assert contract_result["contract"]["real_licenses"] == 0.0
