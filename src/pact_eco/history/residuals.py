"""Create action-level residual samples only after complete final signoff."""

from __future__ import annotations

from datetime import datetime, timezone

from pact_eco.metrics.timing import action_residuals
from pact_eco.models.config import RunConfig
from pact_eco.models.contract import QoRContract
from pact_eco.models.manifest import DesignManifest
from pact_eco.models.trial import ResidualRecord
from pact_eco.utils.ids import stable_digest, stable_id
from pact_eco.verifier.common import metric_definitions_hash


def scenario_signature(design: DesignManifest) -> str:
    """Include scenario identity and SI/variation/PBA semantics in one hash."""

    return stable_digest([scenario.model_dump(mode="json") for scenario in design.scenarios])


def physical_risk_bucket(risk: float) -> str:
    if risk < 0.33:
        return "low"
    if risk < 0.66:
        return "medium"
    return "high"


def design_features(design: DesignManifest) -> dict[str, float]:
    slacks = [
        getattr(slack, check)
        for endpoint in design.endpoints
        for slack in endpoint.scenario_slacks.values()
        for check in ("setup", "hold")
    ]
    return {
        "violation_severity_ps": max(0.0, -min(slacks, default=0.0)),
        "endpoint_count": float(len(design.endpoints)),
        "physical_risk": sum(endpoint.physical.displacement_risk for endpoint in design.endpoints) / max(1, len(design.endpoints)),
    }


def records_from_execution(execution, design: DesignManifest, contract: QoRContract, config: RunConfig) -> list[ResidualRecord]:
    if execution.signoff is None or execution.record.censored or not execution.signoff.complete:
        return []
    residuals = action_residuals(execution.plan.combined_l2, execution.signoff)
    action_mix = "+".join(sorted({action.action_type.value for action in execution.plan.actions}))
    records = []
    recorded_at = datetime.now(timezone.utc)
    for action in execution.plan.actions:
        for endpoint_id in action.target_endpoints:
            for scenario in design.active_scenarios:
                for check in ("setup", "hold"):
                    residual = residuals[endpoint_id][scenario][check]
                    records.append(ResidualRecord(
                        residual_id=stable_id("res", execution.record.trial_id, action.action_id, endpoint_id, scenario, check),
                        design_id=design.design_id,
                        scenario_id=scenario,
                        action_type=action.action_type.value,
                        timing_check=check,
                        fidelity="L2",
                        physical_risk_bucket=physical_risk_bucket(action.physical_risk),
                        residual_ps=residual,
                        recorded_at=recorded_at,
                        source_trial_id=execution.record.trial_id,
                        project_family=design.project_family,
                        units=design.units.model_copy(deep=True),
                        metric_definitions_hash=metric_definitions_hash(contract),
                        scenario_signature=scenario_signature(design),
                        tool_version=config.history.current_tool_version,
                        compatible_tool_versions=[config.history.current_tool_version],
                        violation_structure=action.target_check,
                        eco_config=execution.plan.config_source,
                        action_mix=action_mix,
                        implementation_state="after_extraction",
                        design_features=design_features(design),
                        synthetic=execution.signoff.synthetic,
                    ))
    return records
