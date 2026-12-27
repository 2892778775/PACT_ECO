from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from pact_eco.models.isf import ISFMappingPack
from pact_eco.orchestration.mapping import load_isf_mapping, validate_isf_mapping


def _filled(value):
    if isinstance(value, dict):
        return {key: _filled(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_filled(item) for item in value]
    return "company_private_approved_mapping" if value == "UNCONFIGURED" else value


def _complete_raw(project_root: Path) -> dict:
    source = project_root / "configs/isf_mapping.example.yaml"
    raw = _filled(yaml.safe_load(source.read_text(encoding="utf-8")))
    raw.update({
        "environment": "company_private", "synthetic": False, "allow_network": True,
        "secret_ref": "approved-company-secret-reference",
        "tool_versions": {"company_eda": "approved-version"},
        "license_metrics": {"company_eda_license": "approved-token-usage-source"},
    })
    return raw


def test_m7_example_mapping_is_incomplete_and_read_only(project_root):
    path = project_root / "configs/isf_mapping.example.yaml"
    before = path.read_bytes()
    pack = load_isf_mapping(path)
    report = validate_isf_mapping(pack)
    assert pack.synthetic is True
    assert report["status"] == "incomplete"
    assert report["configuration_complete"] is False
    assert len(report["missing_items"]) == 39
    assert "secret_ref" in report["missing_items"]
    assert "stage_map.SIGNOFF" in report["missing_items"]
    assert report["real_execution_allowed"] is False
    assert report["real_job_submitted"] is False
    assert report["network_requests"] == 0
    assert path.read_bytes() == before


def test_m7_complete_mapping_never_implies_real_adapter_or_execution(project_root):
    pack = ISFMappingPack.model_validate(_complete_raw(project_root))
    report = validate_isf_mapping(pack)
    assert report["configuration_complete"] is True
    assert report["missing_items"] == []
    assert report["status"] == "mapping_complete_adapter_pending"
    assert report["adapter_implemented"] is False
    assert report["real_execution_allowed"] is False
    assert report["real_job_submitted"] is False
    assert report["network_requests"] == 0
    assert report["network_allowed_by_mapping"] is True
    assert report["mapping_declared_synthetic"] is False
    assert report["synthetic"] is True


def test_m7_mapping_schema_rejects_networked_example_and_unknown_fields(project_root):
    raw = _complete_raw(project_root)
    raw.update({"environment": "local_example", "synthetic": True, "allow_network": True})
    with pytest.raises(ValidationError, match="cannot enable network"):
        ISFMappingPack.model_validate(raw)
    raw = _complete_raw(project_root)
    raw["internal_api_url"] = "https://example.invalid"
    with pytest.raises(ValidationError, match="extra_forbidden"):
        ISFMappingPack.model_validate(raw)


def _cli(project_root: Path, *args: str):
    env = {
        key: value for key, value in os.environ.items()
        if not key.startswith(("COV_CORE_", "COVERAGE_"))
    }
    env["PYTHONPATH"] = str(project_root / "src")
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, "-m", "pact_eco.cli", *args], cwd=project_root,
        env=env, text=True, encoding="utf-8", capture_output=True, check=False,
    )


def test_m7_mapping_check_cli_and_invalid_config_exit_code(project_root, tmp_path):
    example = _cli(
        project_root, "orchestrator", "mapping-check",
        "--mapping", "configs/isf_mapping.example.yaml",
    )
    assert example.returncode == 0, example.stderr
    assert json.loads(example.stdout)["status"] == "incomplete"

    complete = tmp_path / "company-private.yaml"
    complete.write_text(yaml.safe_dump(_complete_raw(project_root), sort_keys=True), encoding="utf-8")
    checked = _cli(project_root, "orchestrator", "mapping-check", "--mapping", str(complete))
    assert checked.returncode == 0, checked.stderr
    assert json.loads(checked.stdout)["status"] == "mapping_complete_adapter_pending"
    assert json.loads(checked.stdout)["real_execution_allowed"] is False

    invalid = tmp_path / "invalid.yaml"
    invalid.write_text("schema_version: '2.2'\nunknown: true\n", encoding="utf-8")
    rejected = _cli(project_root, "orchestrator", "mapping-check", "--mapping", str(invalid))
    assert rejected.returncode == 2
    assert json.loads(rejected.stderr)["error_code"] == "PACT-CFG-001"
