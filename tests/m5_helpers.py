from __future__ import annotations

from datetime import datetime, timezone

from pact_eco.history.residuals import design_features, scenario_signature
from pact_eco.models.trial import ResidualRecord
from pact_eco.utils.ids import stable_id
from pact_eco.verifier.common import metric_definitions_hash
from tests.m3_helpers import config_with

NOW = datetime(2026, 12, 25, tzinfo=timezone.utc)


def history_config(config, tmp_path, *, backend="jsonl", auto_record=False):
    suffix = "jsonl" if backend == "jsonl" else "sqlite"
    return config_with(
        config,
        history={
            "enabled": True,
            "backend": backend,
            "store_path": str(tmp_path / f"residuals.{suffix}"),
            "override_dir": str(tmp_path / "overrides"),
            "auto_record": auto_record,
        },
    )


def residual_record(design, contract, config, **updates):
    design_id = updates.pop("design_id", "synthetic_prior")
    scenario = updates.pop("scenario_id", "func_ss")
    check = updates.pop("timing_check", "setup")
    action_type = updates.pop("action_type", "vt_swap")
    values = dict(
        residual_id=stable_id("res", design_id, scenario, check, action_type, len(updates)),
        design_id=design_id,
        scenario_id=scenario,
        action_type=action_type,
        timing_check=check,
        fidelity="L2",
        physical_risk_bucket="low",
        residual_ps=25.0,
        recorded_at=NOW,
        source_trial_id="trial_history",
        project_family=design.project_family,
        units=design.units.model_copy(deep=True),
        metric_definitions_hash=metric_definitions_hash(contract),
        scenario_signature=scenario_signature(design),
        tool_version=config.history.current_tool_version,
        compatible_tool_versions=[config.history.current_tool_version],
        violation_structure="setup",
        eco_config="default",
        action_mix=action_type,
        implementation_state="after_extraction",
        design_features=design_features(design),
        synthetic=True,
    )
    values.update(updates)
    return ResidualRecord.model_validate(values)
