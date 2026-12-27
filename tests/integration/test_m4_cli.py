from __future__ import annotations

import json

import pytest
import yaml

from tests.integration.test_cli import _run_cli
from tests.integration.test_m2_cli import _args, _write_config


def _manifest(project_root, tmp_path, *, rescue=False):
    raw = yaml.safe_load((project_root / "fixtures/design_basic.yaml").read_text(encoding="utf-8"))
    if rescue:
        raw["mock_truth"]["hidden_signoff_slacks"]["ep_001"]["func_ss"]["setup"] = -12.0
        raw["mock_truth"]["rescue_residual_ps"] = 20.0
        raw["mock_truth"]["rescue_signoff_gain_ps"] = 25.0
    else:
        raw["mock_truth"]["checkpoint_wns"] = {"after_apply": {"setup": -10000.0, "hold": -10000.0}}
    path = tmp_path / "m4.yaml"
    path.write_text(yaml.safe_dump(raw, sort_keys=True), encoding="utf-8")
    return path


def test_m4_cli_reports_enforced_censored_stop_and_saved_compute(project_root, tmp_path):
    config = _write_config(project_root, tmp_path)
    manifest = _manifest(project_root, tmp_path)
    result = _run_cli(
        project_root, "run", *_args(project_root, config, str(manifest)),
        "--template", "default", "--stopping-mode", "enforce",
    )
    assert result.returncode == 4
    summary = json.loads(result.stdout)
    assert summary["status"] == "NO_CLEAN_INCUMBENT"
    assert summary["stopped_trial_ids"] == summary["censored_trial_ids"]
    assert len(summary["stopped_trial_ids"]) == 1
    assert summary["saved_compute_cpu_hours"] == pytest.approx(0.04)
    assert summary["active_lease_count"] == summary["orphan_job_count"] == 0


def test_m4_cli_reports_rescue_flow_and_actual_second_flow_count(project_root, tmp_path):
    config = _write_config(project_root, tmp_path)
    manifest = _manifest(project_root, tmp_path, rescue=True)
    result = _run_cli(project_root, "run", *_args(project_root, config, str(manifest)))
    assert result.returncode == 0, result.stderr
    summary = json.loads(result.stdout)
    assert summary["status"] == "SUCCEEDED"
    assert summary["rescue_flow_count"] == 1
    assert summary["eco_flow_count"] == 2
    assert summary["censored_trial_ids"] == []
    assert summary["active_lease_count"] == summary["orphan_job_count"] == 0
