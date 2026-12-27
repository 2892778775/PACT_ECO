from __future__ import annotations

import pytest

from pact_eco.errors import AdapterNotConfiguredError
from pact_eco.orchestration.isf import ISFOrchestratorAdapter


def test_g45_missing_isf_capability_fails_closed_with_local_fallback():
    with pytest.raises(AdapterNotConfiguredError) as caught:
        ISFOrchestratorAdapter(
            backend="isf",
            required_capabilities=["submit_flow", "cancel_flow", "query_checkpoint"],
            available_capabilities=["submit_flow"],
        )
    report = caught.value.diagnostic
    assert report.error_code == "PACT-CAP-004"
    assert report.evidence["missing_capabilities"] == ["cancel_flow", "query_checkpoint"]
    assert report.evidence["available_local_backends"] == ["local_mock", "mock_isf"]
    assert report.impact == {
        "real_job_submitted": False,
        "synthetic_result_returned": False,
        "network_requests": 0,
    }
    assert any("mock_isf" in action for action in report.recommended_actions)
