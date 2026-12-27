from __future__ import annotations

import json

from tests.integration.test_cli import _run_cli
from tests.integration.test_m2_cli import _args, _write_config


def test_m3_portfolio_and_estimate_cli(project_root, tmp_path):
    config = _write_config(project_root, tmp_path)
    args = _args(project_root, config)
    preview = _run_cli(project_root, "portfolio", *args)
    assert preview.returncode == 0, preview.stderr
    portfolio = json.loads(preview.stdout)
    assert [item["name"] for item in portfolio["templates"]] == ["default", "robust", "physical_safe"]
    assert portfolio["implementation_started"] is False

    estimated = _run_cli(project_root, "estimate", *args[:-2])
    assert estimated.returncode == 0, estimated.stderr
    estimate = json.loads(estimated.stdout)["estimate"]
    assert estimate["expected_trials"] == 3
    assert estimate["degradation_options"]


def test_m3_run_cli_reports_early_stop_and_leases(project_root, tmp_path):
    config = _write_config(project_root, tmp_path)
    result = _run_cli(project_root, "run", *_args(project_root, config), "--stopping-mode", "shadow")
    assert result.returncode == 0, result.stderr
    summary = json.loads(result.stdout)
    assert summary["status"] == "SUCCEEDED"
    assert summary["planned_trial_count"] == 3
    assert summary["skipped_trial_count"] == 2
    assert summary["active_lease_count"] == 0
    assert "clean incumbent" in summary["stop_reason"]
