"""Conclusion-evidence-impact-action diagnostics for run failures."""

from __future__ import annotations

from pact_eco.errors import PactError, diagnostic
from pact_eco.models.events import DiagnosticReport


class DiagnosticAdvisor:
    @staticmethod
    def from_error(error: Exception, *, run_id: str, trial_id: str | None = None) -> DiagnosticReport:
        if isinstance(error, PactError):
            report = error.diagnostic.model_copy(deep=True)
            report.run_id = report.run_id or run_id
            report.trial_id = report.trial_id or trial_id
            if not report.recovery_command:
                report.recovery_command = f"pact-eco recover --run runs/{run_id} --mode safe"
            return report
        return diagnostic(
            "PACT-STATE-099",
            f"Unexpected internal error: {type(error).__name__}: {error}",
            run_id=run_id,
            trial_id=trial_id,
            evidence={"exception_type": type(error).__name__},
            impact={"baseline": "unchanged", "trial": "failed"},
            recommended_actions=[
                "Preserve the run directory and inspect the last valid checkpoint.",
                "Generate a support bundle in M6; retry only after reconciliation.",
            ],
            recovery_command=f"pact-eco recover --run runs/{run_id} --mode safe",
            can_resume=False,
            owner="platform",
        )
