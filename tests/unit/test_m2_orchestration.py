from __future__ import annotations

import pytest

from pact_eco.errors import AdapterNotConfiguredError, StateTransitionError
from pact_eco.models.orchestration import CallbackPolicy, FlowRequest, FlowStageSpec
from pact_eco.orchestration.contract_tests import exercise_orchestrator_contract
from pact_eco.orchestration.local import LocalOrchestrator, make_observation
from pact_eco.orchestration.mock_isf import MockISFAdapter


def flow_request(allow_out_of_order=False):
    return FlowRequest(
        request_id="freq_test",
        run_id="run_test",
        trial_id="trial_test",
        plan_id="plan_test",
        idempotency_key="run_test/trial_test/attempt_00",
        baseline_ref="art_baseline",
        change_set_ref="art_change",
        contract_hash="e" * 64,
        stages=[
            FlowStageSpec(stage_id="apply", stage_type="ECO_APPLY", input_refs=["art_baseline"], output_requirements=["action_fidelity"]),
            FlowStageSpec(stage_id="legalize", stage_type="LEGALIZE", input_refs=["art_apply"], output_requirements=["checkpoint_qor"]),
        ],
        checkpoint_map={"after_apply": "apply", "after_legalization": "legalize"},
        resource_policy_ref="resource_test",
        callback_policy=CallbackPolicy(events=["checkpoint_qor"], allow_out_of_order=allow_out_of_order),
        labels={"synthetic": True},
    )


@pytest.mark.parametrize("adapter", [LocalOrchestrator(), MockISFAdapter()])
def test_shared_orchestrator_contract_and_g41_idempotency(adapter):
    result = exercise_orchestrator_contract(adapter, flow_request())
    assert result["status"] == "SUCCEEDED"
    assert result["apply_executions"] == 1.0
    assert result["real_licenses"] == 0.0
    assert adapter.submit_count == 1
    assert not adapter.active_job_ids


def test_idempotency_key_conflict_rejected():
    adapter = LocalOrchestrator()
    request = flow_request()
    adapter.submit(request)
    with pytest.raises(StateTransitionError) as error:
        adapter.submit(request.model_copy(update={"plan_id": "different_plan"}))
    assert error.value.diagnostic.error_code == "PACT-STATE-004"


def test_g42_duplicate_and_out_of_order_callbacks():
    adapter = MockISFAdapter()
    request = flow_request()
    handle = adapter.submit(request)
    first = make_observation(handle.job_id, "apply", 0, "after_apply", {"progress": 0.25})
    second = make_observation(handle.job_id, "legalize", 1, "after_legalization", {"progress": 0.5})
    assert adapter.inject_callback(handle, second) == "paused"
    assert adapter.get_status(handle) == "PAUSED"
    assert adapter.inject_callback(handle, first) == "accepted"
    assert adapter.inject_callback(handle, first) == "duplicate"
    assert adapter.inject_callback(handle, second) == "accepted"
    assert [event.sequence for event in adapter.jobs[handle.job_id].observations] == [0, 1]


def test_g42_reorders_only_when_explicitly_allowed():
    adapter = MockISFAdapter()
    handle = adapter.submit(flow_request(allow_out_of_order=True))
    first = make_observation(handle.job_id, "apply", 0, "after_apply")
    second = make_observation(handle.job_id, "legalize", 1, "after_legalization")
    assert adapter.inject_callback(handle, second) == "accepted"
    assert adapter.inject_callback(handle, first) == "accepted"
    assert [event.sequence for event in adapter.jobs[handle.job_id].observations] == [0, 1]


def test_g43_terminal_unknown_never_blindly_retries():
    adapter = MockISFAdapter(unknown_terminal=True)
    handle = adapter.submit(flow_request())
    assert adapter.get_status(handle) == "TERMINAL_UNKNOWN"
    with pytest.raises(StateTransitionError) as error:
        adapter.execute_next(handle)
    assert error.value.diagnostic.error_code == "PACT-STATE-009"
    assert adapter.reconcile()["terminal_unknown_job_ids"] == [handle.job_id]


def test_g47_cancel_release_unknown_requires_reconciliation():
    adapter = MockISFAdapter()
    adapter.unknown_on_cancel = True
    handle = adapter.submit(flow_request())
    assert adapter.cancel(handle, "test cancel") == "TERMINAL_UNKNOWN"
    adapter.release(handle)
    assert adapter.jobs[handle.job_id].reconciliation_required
    assert not adapter.jobs[handle.job_id].released
    adapter.confirm_release(handle)
    assert adapter.jobs[handle.job_id].released


def test_mock_isf_missing_capability_fails_explicitly():
    adapter = MockISFAdapter(missing_capabilities=["artifact_upload"])
    with pytest.raises(AdapterNotConfiguredError):
        adapter.submit(flow_request())
