"""Deterministic Stop and configurable shadow/enforce probability stopping."""

from __future__ import annotations

from pact_eco.models.config import RunConfig
from pact_eco.models.contract import QoRContract
from pact_eco.models.orchestration import FlowObservation
from pact_eco.models.trial import RepairPlan, StopDecision
from pact_eco.stopping.predictor import CheckpointPredictor
from pact_eco.verifier.incumbent import IncumbentSelection


class StoppingPolicy:
    def __init__(self, *, plan: RepairPlan, contract: QoRContract, config: RunConfig, safe_mode: bool = False) -> None:
        self.contract = contract
        self.config = config
        self.predictor = CheckpointPredictor(plan=plan, contract=contract, config=config)
        self.mode = "off" if safe_mode else config.run.stopping_mode

    def deterministic_stop(self, observation: FlowObservation) -> StopDecision | None:
        if observation.qor.get("change_set_fidelity_violation", 0.0):
            return self._decision(observation, "change_set_fidelity_violation")
        side = observation.qor
        hard = self.contract.hard_constraints
        checks = [
            ("area_increase_pct", hard.area_increase_pct_max, "unrecoverable_area_violation"),
            ("total_power_increase_pct", hard.total_power_increase_pct_max, "unrecoverable_power_violation"),
            ("leakage_power_increase_pct", hard.leakage_power_increase_pct_max, "unrecoverable_leakage_power_violation"),
            ("new_drc_violations", hard.new_drc_violations_max, "unrecoverable_drc_violation"),
        ]
        for field, limit, reason in checks:
            if side.get(field, 0.0) > limit:
                return self._decision(observation, reason)
        return None

    def probability_decision(
        self,
        observation: FlowObservation,
        *,
        incumbent: IncumbentSelection | None,
    ) -> StopDecision | None:
        if self.mode == "off":
            return None
        estimate = self.predictor.estimate(observation, incumbent=incumbent)
        should_stop = estimate.probability_valid < estimate.threshold
        reason = "probability_valid_below_threshold"
        if (
            incumbent is not None
            and estimate.probability_better_than_incumbent is not None
            and estimate.probability_better_than_incumbent < estimate.threshold
        ):
            should_stop = True
            reason = "probability_better_than_incumbent_below_threshold"
        return StopDecision(
            decision="stop" if should_stop else "continue",
            reason=reason if should_stop else "probability_valid_above_threshold",
            probability_valid=estimate.probability_valid,
            probability_better_than_incumbent=estimate.probability_better_than_incumbent,
            model_version=estimate.model_version,
            shadow_only=self.mode == "shadow",
            checkpoint=observation.checkpoint,
            threshold=estimate.threshold,
            distribution=estimate.distribution,
            incumbent_present=incumbent is not None,
        )

    @staticmethod
    def _decision(observation: FlowObservation, reason: str) -> StopDecision:
        return StopDecision(
            decision="stop",
            reason=reason,
            shadow_only=False,
            checkpoint=observation.checkpoint,
            model_version="deterministic-contract-v1",
        )
