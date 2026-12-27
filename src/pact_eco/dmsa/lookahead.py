"""V0/V1 protection and V2 lookahead classification."""

from __future__ import annotations

from pact_eco.models.manifest import DesignManifest
from pact_eco.models.qor import LookaheadReport


def classify_lookahead(
    design: DesignManifest,
    predicted_slacks: dict[str, dict[str, dict[str, float]]],
    *,
    setup_margin_ps: float,
    hold_margin_ps: float,
    near_critical_margin_ps: float,
    lookahead_margin_ps: float,
    fidelity: str,
) -> LookaheadReport:
    v0: list[str] = []
    v1: list[str] = []
    v2: list[str] = []
    risks: dict[str, float] = {}
    for endpoint in sorted(design.endpoints, key=lambda item: item.endpoint_id):
        baseline = endpoint.scenario_slacks
        margins = {"setup": setup_margin_ps, "hold": hold_margin_ps}
        violating = any(
            getattr(slack, check) < margins[check]
            for slack in baseline.values()
            for check in ("setup", "hold")
        )
        near = any(
            getattr(slack, check) < max(margins[check], near_critical_margin_ps)
            for slack in baseline.values()
            for check in ("setup", "hold")
        )
        if violating:
            v0.append(endpoint.endpoint_id)
        elif fidelity == "L2" and near:
            v1.append(endpoint.endpoint_id)
        elif fidelity == "L2":
            lookahead = any(
                getattr(slack, check) < max(margins[check], lookahead_margin_ps)
                for slack in baseline.values()
                for check in ("setup", "hold")
            )
            predicted_near = any(
                predicted_slacks[endpoint.endpoint_id][scenario][check]
                < max(margins[check], near_critical_margin_ps)
                for scenario in design.active_scenarios
                for check in ("setup", "hold")
            )
            if lookahead or predicted_near:
                v2.append(endpoint.endpoint_id)
                worst = min(
                    predicted_slacks[endpoint.endpoint_id][scenario][check] - margins[check]
                    for scenario in design.active_scenarios
                    for check in ("setup", "hold")
                )
                risks[endpoint.endpoint_id] = max(0.0, near_critical_margin_ps - worst)
    return LookaheadReport(
        v0_endpoint_ids=v0,
        v1_endpoint_ids=v1,
        v2_endpoint_ids=v2,
        protected_endpoint_ids=sorted(set(v0 + v1)) if fidelity == "L2" else v0,
        v2_risks=risks,
    )
