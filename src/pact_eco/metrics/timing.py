"""Residual calculations after signoff, never before the truth boundary."""

from __future__ import annotations

from pact_eco.models.qor import PlanEvaluation, SignoffResult


def action_residuals(predicted: PlanEvaluation, signoff: SignoffResult) -> dict[str, dict[str, dict[str, float]]]:
    residuals: dict[str, dict[str, dict[str, float]]] = {}
    for endpoint, scenario_values in signoff.predicted_slacks.items():
        residuals[endpoint] = {}
        for scenario, actual in scenario_values.items():
            prediction = predicted.predicted_slacks[endpoint][scenario]
            residuals[endpoint][scenario] = {
                "setup": prediction.setup - actual.setup,
                "hold": prediction.hold - actual.hold,
            }
    return residuals


def residual_summary(residuals: dict[str, dict[str, dict[str, float]]]) -> dict[str, float]:
    setup = [values["setup"] for scenarios in residuals.values() for values in scenarios.values()]
    hold = [values["hold"] for scenarios in residuals.values() for values in scenarios.values()]
    return {
        "setup_mae_ps": sum(abs(value) for value in setup) / len(setup) if setup else 0.0,
        "hold_mae_ps": sum(abs(value) for value in hold) / len(hold) if hold else 0.0,
        "sample_count": float(len(setup) + len(hold)),
    }
