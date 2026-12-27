from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from pact_eco.errors import ConfigError
from pact_eco.replay import ReplayService
from pact_eco.replay.service import TraceReplayEvent
from pact_eco.utils.ids import stable_digest
from pact_eco.utils.jsonl import read_jsonl, write_jsonl
from tests.m2_helpers import basic_truth, engine_for


def service(basic_design, contract, run_config):
    return ReplayService(design=basic_design, contract=contract, config=run_config)


def test_g49_history_replay_metrics_ablation_and_hard_compatibility(project_root, basic_design, contract, run_config, tmp_path):
    path = project_root / "fixtures/history_seed.jsonl"
    before = path.read_bytes()
    replay = service(basic_design, contract, run_config)
    report = replay.history(path)
    assert report.metrics["residual_sample_count"] == 2
    assert report.metrics["residual_mae_ps"] == pytest.approx(6.5)
    assert report.metrics["residual_p90_ps"] == report.metrics["residual_p95_ps"] == 9.0
    assert report.comparison["variants"]["current-only"]["residual_sample_count"] == 1
    assert report.comparison["variants"]["global-only"]["residual_sample_count"] == 1
    assert report.read_only and not report.baseline_modified and path.read_bytes() == before
    assert replay.history(path).input_hash == report.input_hash

    raw = read_jsonl(path)
    raw[0]["units"]["time"] = "ns"
    invalid = tmp_path / "invalid_history.jsonl"
    write_jsonl(invalid, raw)
    with pytest.raises(ConfigError, match="incompatible metric or tool semantics") as error:
        replay.history(invalid)
    assert error.value.diagnostic.error_code == "PACT-DATA-204"


def test_trace_replay_verifies_event_metric_and_artifact_hash(project_root, basic_design, contract, run_config, tmp_path):
    source = project_root / "fixtures/mock_isf_trace.jsonl"
    replay = service(basic_design, contract, run_config)
    report = replay.trace(source)
    assert report.trace["event_count"] == 1
    assert report.trace["artifact_hashes_verified"] is True
    assert report.trace["jobs_submitted"] == 0

    raw = read_jsonl(source)
    artifact = tmp_path / "design_basic.yaml"
    artifact.write_bytes((project_root / "fixtures/design_basic.yaml").read_bytes())
    raw[0]["artifact_refs"][0]["locator"] = artifact.name
    trace = tmp_path / "trace.jsonl"
    write_jsonl(trace, raw)
    artifact.write_text(artifact.read_text(encoding="utf-8") + "\n# tampered\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="size or SHA-256 hash mismatch") as error:
        replay.trace(trace)
    assert error.value.diagnostic.error_code == "PACT-DATA-214"

    raw = read_jsonl(source)
    raw[0]["metric_definitions_hash"] = "f" * 64
    event = TraceReplayEvent.model_validate(raw[0])
    raw[0]["event_hash"] = stable_digest(event.model_dump(mode="json", exclude={"event_hash"}))
    write_jsonl(trace, raw)
    with pytest.raises(ConfigError, match="metric definitions"):
        replay.trace(trace)


def test_g38_run_replay_reports_closure_interval_and_resource_estimate_error(basic_design, run_config, contract, action_templates, tmp_path):
    result = engine_for(
        basic_design, contract, run_config, action_templates, basic_truth(), tmp_path, "local_mock"
    ).run(["default"])
    before = hashlib.sha256(result.run_dir.joinpath("summary.json").read_bytes()).hexdigest()
    report = service(basic_design, contract, run_config).runs([result.run_dir])
    assert report.metrics["closure_at_1"] == report.metrics["overall_closure_at_1"] == 1.0
    assert report.metrics["eligible_coverage"] == 1.0
    assert report.metrics["residual_sample_count"] > 0
    assert report.metrics["interval_coverage"] is not None
    assert set(report.metrics["resource_estimate_error"]) == {"cpu_hours", "wall_minutes", "disk_gb"}
    assert report.runs[0].resource_estimate_absolute_error["cpu_hours"] >= 0.0
    assert result.summary.estimated_cpu_hours > 0.0
    assert result.metrics.resource_estimate_error == report.runs[0].resource_estimate_error
    assert hashlib.sha256(result.run_dir.joinpath("summary.json").read_bytes()).hexdigest() == before
