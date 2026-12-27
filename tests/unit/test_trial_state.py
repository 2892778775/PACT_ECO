from __future__ import annotations

import pytest
from pydantic import ValidationError

from pact_eco.errors import StateTransitionError
from pact_eco.models.trial import (
    RuntimeBudget,
    TrialConfig,
    TrialRecord,
    TrialStatus,
)


def make_record(status=TrialStatus.CREATED, censored=False):
    config = TrialConfig(
        trial_id="trial_001",
        baseline_id="baseline_001",
        config_source="default",
        seed=20261224,
        allowed_methods=["vt_swap"],
        runtime_budget={"max_wall_minutes": 30, "max_cpu_hours": 1, "max_dmsa_workers": 1},
        model_versions={"residual": "global-v1"},
    )
    return TrialRecord(
        run_id="run_001",
        iteration_id="iteration_001",
        trial_id="trial_001",
        plan_id=None,
        baseline_id="baseline_001",
        config=config,
        contract_hash="a" * 64,
        tool_versions={"mock": "1.0"},
        model_versions={"residual": "global-v1"},
        status=status,
        censored=censored,
        synthetic=True,
    )


def test_valid_path_and_illegal_transition():
    record = make_record()
    record.transition_to(TrialStatus.PLANNED)
    record.transition_to(TrialStatus.DMSA_L1)
    record.transition_to(TrialStatus.DMSA_L2)
    with pytest.raises(StateTransitionError):
        record.transition_to(TrialStatus.SIGNOFF)
    with pytest.raises(StateTransitionError):
        record.transition_to(TrialStatus.ACCEPTED, verifier_authorized=True)


def test_only_verifier_can_accept_after_signoff():
    record = make_record(TrialStatus.SIGNOFF)
    with pytest.raises(StateTransitionError) as error:
        record.transition_to(TrialStatus.ACCEPTED)
    assert error.value.diagnostic.error_code == "PACT-STATE-001"
    record.transition_to(TrialStatus.ACCEPTED, verifier_authorized=True)
    assert record.status == TrialStatus.ACCEPTED


def test_stopped_without_signoff_is_censored():
    with pytest.raises(ValidationError):
        make_record(TrialStatus.STOPPED, censored=False)
    assert make_record(TrialStatus.STOPPED, censored=True).censored


def test_rescue_budget_enforced():
    record = make_record(TrialStatus.ROUTING)
    record.transition_to(TrialStatus.RESCUE_PENDING)
    assert record.rescue_flows_used == 1
    record.transition_to(TrialStatus.DMSA_L2)
    record.transition_to(TrialStatus.READY_FOR_IMPLEMENTATION)
    record.transition_to(TrialStatus.APPLYING)
    with pytest.raises(StateTransitionError) as error:
        record.transition_to(TrialStatus.RESCUE_PENDING)
    assert error.value.diagnostic.error_code == "PACT-STATE-003"
