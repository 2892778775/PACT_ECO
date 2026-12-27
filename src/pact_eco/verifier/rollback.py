"""Non-destructive rollback records; the immutable baseline is never edited."""

from __future__ import annotations

from pact_eco.models.base import SchemaModel
from pact_eco.models.trial import TrialRecord, TrialStatus


class RollbackReport(SchemaModel):
    run_id: str
    trial_id: str
    status: str
    baseline_preserved: bool = True
    artifacts_retained_for_audit: bool = True
    reason: str
    synthetic: bool = True


class RollbackManager:
    def rollback(self, record: TrialRecord, reason: str, *, incumbent: bool = False) -> RollbackReport:
        if incumbent:
            raise ValueError("The selected incumbent cannot be rolled back as a non-incumbent trial")
        if record.status not in {
            TrialStatus.ACCEPTED,
            TrialStatus.REJECTED,
            TrialStatus.FAILED,
            TrialStatus.STOPPED,
            TrialStatus.ABSTAINED,
        }:
            raise ValueError("Rollback requires a terminal non-incumbent trial")
        record.rollback_complete = True
        return RollbackReport(
            run_id=record.run_id,
            trial_id=record.trial_id,
            status="ROLLED_BACK",
            reason=reason,
        )
