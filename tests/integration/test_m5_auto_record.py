from __future__ import annotations

from pact_eco.adapters.mock_dmsa import load_design_manifest
from pact_eco.adapters.mock_truth import load_mock_truth
from pact_eco.history.store import open_trial_store
from pact_eco.runner import MockRunEngine
from tests.integration.test_m4_cli import _manifest
from tests.m3_helpers import config_with
from tests.m5_helpers import history_config


def test_clean_signoff_auto_records_but_censored_trial_does_not(project_root, run_config, contract, action_templates, tmp_path):
    manifest = _manifest(project_root, tmp_path)
    design = load_design_manifest(manifest)
    truth = load_mock_truth(manifest)
    clean_config = config_with(
        history_config(run_config, tmp_path / "clean", auto_record=True),
        run={"output_dir": str(tmp_path / "clean_runs")},
    )
    result = MockRunEngine(
        design=design, contract=contract, config=clean_config,
        templates=action_templates, truth=truth,
    ).run(["default"])
    assert result.summary.status == "SUCCEEDED"
    records = open_trial_store(clean_config).load()
    assert records
    assert {record.source_trial_id for record in records} == {result.summary.accepted_trial_id}
    assert all(record.synthetic and record.fidelity == "L2" for record in records)
    # Store upsert makes a repeated append of the same evidence idempotent.
    open_trial_store(clean_config).append(records)
    assert len(open_trial_store(clean_config).load()) == len(records)

    censored_config = config_with(
        history_config(run_config, tmp_path / "censored", auto_record=True),
        run={"output_dir": str(tmp_path / "censored_runs"), "stopping_mode": "enforce"},
    )
    stopped = MockRunEngine(
        design=design, contract=contract, config=censored_config,
        templates=action_templates, truth=truth,
    ).run(["default"])
    assert stopped.summary.status == "NO_CLEAN_INCUMBENT"
    assert any(execution.record.censored and execution.record.status.value == "STOPPED" for execution in stopped.executions)
    assert open_trial_store(censored_config).load() == []
