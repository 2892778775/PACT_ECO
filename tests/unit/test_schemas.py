from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from pact_eco.artifacts.refs import ArtifactRef
from pact_eco.models.manifest import HandoffManifest
from pact_eco.models.orchestration import FlowRequest
from pact_eco.models.qor import TimingMetrics


def test_tns_only_accumulates_negative_slack():
    metrics = TimingMetrics.from_slacks([-80.0, 20.0, -15.0], margin_ps=5.0)
    assert metrics.wns_ps == -85.0
    assert metrics.tns_ps == -105.0
    assert metrics.nvp == 2
    clean = TimingMetrics.from_slacks([5.0, 20.0], margin_ps=5.0)
    assert clean.tns_ps == 0.0
    assert clean.nvp == 0


def test_artifact_and_flow_request_schemas():
    artifact = ArtifactRef(
        artifact_id="art_001",
        artifact_type="change_set",
        backend="local",
        locator="relative/change.json",
        hash="b" * 64,
        size_bytes=128,
        confidentiality="synthetic",
    )
    assert artifact.retention.protected is False
    request = FlowRequest(
        request_id="freq_001",
        run_id="run_001",
        trial_id="trial_001",
        plan_id="plan_001",
        idempotency_key="run_001/trial_001/after_apply/attempt_00",
        baseline_ref="art_baseline",
        change_set_ref="art_001",
        contract_hash="c" * 64,
        stages=[
            {
                "stage_id": "apply",
                "stage_type": "ECO_APPLY",
                "input_refs": ["art_baseline", "art_001"],
                "output_requirements": ["execution_receipt"],
            }
        ],
        checkpoint_map={"after_apply": "apply"},
        resource_policy_ref="resource_001",
        callback_policy={"events": ["stage_finished"], "allow_out_of_order": False},
        labels={"synthetic": True},
    )
    assert request.callback_policy.allow_out_of_order is False
    with pytest.raises(ValidationError):
        ArtifactRef.model_validate({**artifact.model_dump(), "hash": "not-a-hash"})


def test_handoff_manifest_fixture_is_valid_and_non_sensitive(project_root):
    raw = json.loads((project_root / "handoff/handoff_manifest.json").read_text(encoding="utf-8"))
    manifest = HandoffManifest.model_validate(raw)
    assert manifest.sensitive_data_included is False
    assert manifest.spec_version == "2.2"
    assert manifest.pending_company_mappings
