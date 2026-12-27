from __future__ import annotations

import json

import pytest

from pact_eco.adapters.mock_truth import MockTruth
from pact_eco.errors import SimulatedCrashError
from pact_eco.models.trial import TrialStatus
from pact_eco.ops.recovery import JournalStore, RunJournal
from pact_eco.planner.portfolio import build_repair_plan
from pact_eco.utils.jsonl import read_jsonl
from tests.m2_helpers import basic_truth, engine_for


def test_g24_g33_crash_recovery_and_resume_do_not_repeat_apply(basic_design, run_config, contract, action_templates, tmp_path):
    truth = basic_truth()
    truth.crash_at_checkpoint = "after_legalization"
    plan = build_repair_plan(basic_design, contract, run_config, action_templates)
    with pytest.raises(SimulatedCrashError) as error:
        engine_for(basic_design, contract, run_config, action_templates, truth, tmp_path).run()
    assert error.value.diagnostic.error_code == "PACT-STATE-010"
    assert "pact-eco recover" in error.value.diagnostic.recovery_command
    run_dir = tmp_path / plan.run_id
    journal = RunJournal.model_validate_json((run_dir / "journal.json").read_text(encoding="utf-8"))
    assert journal.status == "CRASHED"
    assert journal.recovery_required
    assert journal.active_jobs == {}
    assert not (run_dir / "run.lock").exists()
    events = read_jsonl(run_dir / "events.jsonl")
    assert any(event["event_type"] == "diagnostic" for event in events)
    report = JournalStore(run_dir).recover(journal)
    assert report.can_resume
    assert journal.safe_mode

    # Resume with the injected crash removed; after_apply is restored from its verified hash.
    result = engine_for(basic_design, contract, run_config, action_templates, basic_truth(), tmp_path).run(resume=True)
    execution = result.executions[0]
    assert execution.record.status == TrialStatus.ACCEPTED
    assert execution.receipt.actual_usage["apply_executions"] == 0.0
    assert result.summary.orphan_job_count == 0
    resumed_events = read_jsonl(run_dir / "events.jsonl")
    assert any(event["event_type"] == "diagnostic" for event in resumed_events)
    assert any(event["event_type"] == "checkpoint_restored" for event in resumed_events)


def test_recovery_is_idempotent(tmp_path):
    from pact_eco.ops.recovery import RunJournal

    store = JournalStore(tmp_path)
    journal = RunJournal(run_id="run_test", config_hash="a" * 64, status="CRASHED", recovery_required=True)
    store.save(journal)
    first = store.recover(journal)
    history = list(journal.recovery_history)
    second = store.recover(journal)
    assert first.can_resume and second.can_resume
    assert journal.recovery_history == history
