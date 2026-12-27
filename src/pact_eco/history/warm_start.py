"""Hard-filtered neighbor retrieval and global/neighbor/current-design shrinkage."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from math import exp
from pathlib import Path

from pydantic import ValidationError

from pact_eco.errors import ConfigError, diagnostic
from pact_eco.history.residuals import design_features, physical_risk_bucket, scenario_signature
from pact_eco.history.store import open_trial_store
from pact_eco.models.config import RunConfig
from pact_eco.models.contract import QoRContract
from pact_eco.models.history import DesignCalibration, WarmStartSummary
from pact_eco.models.manifest import DesignManifest
from pact_eco.models.policy import EngineerOverride
from pact_eco.models.trial import ResidualRecord
from pact_eco.overrides.scope import effect_targets_action, override_sort_key, scope_matches
from pact_eco.utils.ids import stable_digest
from pact_eco.utils.jsonl import read_jsonl
from pact_eco.utils.weighted_stats import weighted_quantile
from pact_eco.verifier.common import metric_definitions_hash


@dataclass(frozen=True)
class MarginEstimate:
    margin_ps: float
    bias_ps: float
    confidence: float
    interval_scale: float
    sample_count: int
    source: str


class WarmStartResult:
    """Planner-visible warm-start context; contains no hidden signoff truth."""

    def __init__(
        self,
        *,
        design: DesignManifest,
        contract: QoRContract,
        config: RunConfig,
        config_source: str,
        records: list[ResidualRecord],
        calibrations: list[DesignCalibration],
        overrides: list[EngineerOverride],
        now: datetime,
        plan_id: str | None = None,
        trial_id: str | None = None,
    ) -> None:
        self.design = design
        self.contract = contract
        self.config = config
        self.config_source = config_source
        self.records = records
        self.calibrations = calibrations
        self.overrides = sorted(overrides, key=override_sort_key)
        self.now = now
        self.plan_id = plan_id
        self.trial_id = trial_id
        self._confidence = 0.0
        self._neighbor_count = 0
        self._source = "global" if records else "global_default"
        self._max_margin = max((record.residual_ps for record in records), default=0.0)
        self._design_confidence = max((
            exp(-(self._design_distance(record) ** 2) / self.config.history.similarity_tau)
            for record in records
        ), default=0.0)
        self.fingerprint = stable_digest(
            [record.residual_id for record in records],
            [item.model_dump(mode="json") for item in calibrations],
            [item.model_dump(mode="json") for item in self.overrides],
        )

    def margin_for(
        self,
        *,
        action,
        scenario: str,
        check: str,
        config_source: str | None = None,
    ) -> MarginEstimate:
        candidates = [
            record for record in self.records
            if record.action_type == action.action_type.value
            and record.scenario_id == scenario
            and record.timing_check == check
            and record.fidelity == "L2"
        ]
        if not candidates:
            margin, bias, interval_scale = self._apply_design_local_corrections(
                action, scenario, check, 0.0, 0.0, 1.25 if self.records else 1.0
            )
            return MarginEstimate(margin, bias, 0.0, interval_scale, 0, "global_default")
        values = [record.residual_ps for record in candidates]
        global_records = [record for record in candidates if record.design_id == "global"]
        global_q = weighted_quantile(
            [record.residual_ps for record in global_records],
            self.config.models.residual_quantile,
            [record.sample_weight for record in global_records],
        ) if global_records else None
        neighbors = []
        for record in candidates:
            distance = self._distance(record, action, config_source or self.config_source)
            weight = exp(-(distance ** 2) / self.config.history.similarity_tau)
            neighbors.append((record, distance, weight))
        nearest = min(distance for _, distance, _ in neighbors)
        confidence = exp(-(nearest ** 2) / self.config.history.similarity_tau)
        neighbor_weights = [weight * record.sample_weight for record, _, weight in neighbors]
        neighbor_q = weighted_quantile(
            values, self.config.models.residual_quantile, neighbor_weights
        ) if sum(neighbor_weights) > 0.0 else None
        if global_q is not None and neighbor_q is not None:
            base = (1.0 - confidence) * global_q + confidence * neighbor_q
        elif global_q is not None:
            base = global_q
        elif confidence >= self.config.models.min_neighbor_confidence and neighbor_q is not None:
            base = neighbor_q
        else:
            base = 0.0
        current = [record for record in candidates if record.design_id == self.design.design_id]
        source = "neighbor" if confidence >= self.config.models.min_neighbor_confidence else (
            "global" if global_q is not None else "global_default"
        )
        if current:
            current_q = weighted_quantile(
                [record.residual_ps for record in current], self.config.models.residual_quantile
            )
            assert current_q is not None
            current_weight = len(current) / (len(current) + self.config.history.min_samples)
            base = (1.0 - current_weight) * base + current_weight * current_q
            source = "current_design"
        margin = max(0.0, base) + 2.0 * action.physical_risk
        bias = base
        interval_scale = 1.0 + 0.75 * (1.0 - confidence)
        if len(candidates) < self.config.history.min_samples:
            interval_scale += 0.25
        margin, bias, interval_scale = self._apply_design_local_corrections(
            action, scenario, check, margin, bias, interval_scale
        )
        self._confidence = max(self._confidence, confidence)
        self._neighbor_count = max(self._neighbor_count, len(neighbors))
        if source == "current_design" or (source == "neighbor" and self._source != "current_design"):
            self._source = source
        return MarginEstimate(margin, bias, confidence, interval_scale, len(candidates), source)

    def action_masked(self, action) -> bool:
        for override in self.overrides:
            if override.effect.type != "action_mask" or not effect_targets_action(override, action):
                continue
            if any(
                scope_matches(
                    override.scope,
                    design_id=self.design.design_id,
                    project_family=self.design.project_family,
                    plan_id=self.plan_id,
                    trial_id=self.trial_id,
                    action=action,
                    scenario=scenario,
                )
                for scenario in self.design.active_scenarios
            ):
                return True
        return False

    def portfolio(self, template_names: list[str]) -> list[str]:
        names = list(template_names)
        recommended = self.summary().recommended_template
        if recommended in names:
            names.remove(recommended)
            names.insert(0, recommended)
        return names

    def summary(self) -> WarmStartSummary:
        reliable = max(self._confidence, self._design_confidence) >= self.config.models.min_neighbor_confidence
        recommended = "default"
        if reliable and self._max_margin > 10.0 and "robust" in self.config.planner.initial_templates:
            recommended = "robust"
        return WarmStartSummary(
            confidence=max(self._confidence, self._design_confidence),
            neighbor_count=self._neighbor_count,
            source=self._source,
            fingerprint=self.fingerprint,
            default_trial_required=not reliable,
            recommended_template=recommended,
            calibration_ids=[item.calibration_id for item in self.calibrations],
            override_ids=[item.override_id for item in self.overrides],
            synthetic=True,
        )

    def _design_distance(self, record: ResidualRecord) -> float:
        if record.design_id == self.design.design_id:
            return 0.0
        current_features = design_features(self.design)
        return sum((
            abs(record.design_features.get("violation_severity_ps", 0.0) - current_features["violation_severity_ps"]) / 100.0,
            abs(record.design_features.get("endpoint_count", 0.0) - current_features["endpoint_count"]) / 10.0,
            abs(record.design_features.get("physical_risk", 0.0) - current_features["physical_risk"]),
            0.25 if record.project_family != self.design.project_family else 0.0,
        ))

    def _distance(self, record: ResidualRecord, action, config_source: str) -> float:
        design_distance = self._design_distance(record)
        violation_distance = float(record.violation_structure != action.target_check)
        physical_distance = float(record.physical_risk_bucket != physical_risk_bucket(action.physical_risk))
        config_distance = float(record.eco_config != config_source)
        action_distance = float(action.action_type.value not in record.action_mix.split("+"))
        state_distance = float(record.implementation_state != "after_extraction")
        distance_squared = (
            0.30 * design_distance ** 2
            + 0.20 * violation_distance ** 2
            + 0.15 * physical_distance ** 2
            + 0.10 * config_distance ** 2
            + 0.15 * action_distance ** 2
            + 0.10 * state_distance ** 2
        )
        return distance_squared ** 0.5

    def _apply_design_local_corrections(self, action, scenario, check, margin, bias, interval_scale):
        for calibration in self.calibrations:
            if calibration.design_id != self.design.design_id:
                continue
            if calibration.action_types and action.action_type.value not in calibration.action_types:
                continue
            if check == "setup":
                margin += max(0.0, calibration.setup_optimism_bias_ps)
                bias += calibration.setup_optimism_bias_ps
            margin += calibration.additional_guardband_ps
            interval_scale *= 1.0 + calibration.increase_uncertainty_pct / 100.0
        for override in self.overrides:
            if override.effect.type != "residual_bias" or not effect_targets_action(override, action):
                continue
            if not scope_matches(
                override.scope,
                design_id=self.design.design_id,
                project_family=self.design.project_family,
                plan_id=self.plan_id,
                trial_id=self.trial_id,
                action=action,
                scenario=scenario,
            ):
                continue
            if check == "setup":
                margin += max(0.0, override.effect.setup_optimism_bias_ps)
                bias += override.effect.setup_optimism_bias_ps
            margin += override.effect.additional_guardband_ps
            interval_scale *= 1.0 + override.effect.increase_uncertainty_pct / 100.0
        return margin, bias, interval_scale


class WarmStartService:
    def __init__(
        self,
        *,
        design: DesignManifest,
        contract: QoRContract,
        config: RunConfig,
        config_source: str = "default",
        now: datetime | None = None,
        exclude_design: bool = False,
        exclude_project_family: bool = False,
        plan_id: str | None = None,
        trial_id: str | None = None,
    ) -> None:
        self.design = design
        self.contract = contract
        self.config = config
        self.config_source = config_source
        current_time = now or datetime.now(timezone.utc)
        self.now = current_time.replace(tzinfo=current_time.tzinfo or timezone.utc)
        self.exclude_design = exclude_design
        self.exclude_project_family = exclude_project_family
        self.plan_id = plan_id
        self.trial_id = trial_id

    def load(self) -> WarmStartResult:
        records = [record for record in open_trial_store(self.config).load() if self._compatible(record)]
        if self.exclude_design:
            records = [record for record in records if record.design_id != self.design.design_id]
        if self.exclude_project_family:
            records = [record for record in records if record.project_family != self.design.project_family]
        calibrations = [
            item for item in self._load_optional(
                Path(self.config.history.override_dir) / "calibrations.jsonl", DesignCalibration
            )
            if item.design_id == self.design.design_id
        ]
        overrides = [
            item for item in self._load_optional(
                Path(self.config.history.override_dir) / "overrides.jsonl", EngineerOverride
            )
            if self._override_active(item)
        ]
        return WarmStartResult(
            design=self.design,
            contract=self.contract,
            config=self.config,
            config_source=self.config_source,
            records=records,
            calibrations=calibrations,
            overrides=overrides,
            now=self.now,
            plan_id=self.plan_id,
            trial_id=self.trial_id,
        )

    def _compatible(self, record: ResidualRecord) -> bool:
        if record.metric_definitions_hash != metric_definitions_hash(self.contract):
            return False
        if record.units != self.design.units or record.scenario_signature != scenario_signature(self.design):
            return False
        if self.config.history.current_tool_version not in set(record.compatible_tool_versions).union({record.tool_version}):
            return False
        recorded = record.recorded_at.replace(tzinfo=record.recorded_at.tzinfo or timezone.utc)
        age = self.now - recorded
        if age.total_seconds() < 0 or age.days > self.config.history.max_age_days:
            return False
        return True

    def _override_active(self, override: EngineerOverride) -> bool:
        if override.revoked or override.approval.status != "approved":
            return False
        expires = override.application.expires_at
        expires = expires.replace(tzinfo=expires.tzinfo or timezone.utc)
        return self.now < expires

    @staticmethod
    def _load_optional(path: Path, model):
        if not path.exists():
            return []
        try:
            return [model.model_validate(item) for item in read_jsonl(path)]
        except (OSError, ValueError, ValidationError) as error:
            raise ConfigError(
                diagnostic(
                    "PACT-DATA-101",
                    f"Cannot load warm-start metadata from {path}: {error}",
                    owner="user",
                )
            ) from error
