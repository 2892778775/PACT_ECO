"""Deterministic synthetic checkpoint validity estimates with no hidden-truth access."""

from __future__ import annotations

from dataclasses import dataclass
from math import erf, sqrt

from pact_eco.models.config import RunConfig
from pact_eco.models.contract import QoRContract
from pact_eco.models.orchestration import FlowObservation
from pact_eco.models.trial import DistributionEstimate, RepairPlan
from pact_eco.verifier.incumbent import IncumbentSelection

_MODEL_VERSION = "checkpoint-prior-v1"


@dataclass(frozen=True)
class ValidityEstimate:
    distribution: DistributionEstimate
    probability_valid: float
    probability_better_than_incumbent: float | None
    threshold: float
    model_version: str = _MODEL_VERSION


class CheckpointPredictor:
    """Use only L2 predictions and information released at the current checkpoint."""

    def __init__(self, *, plan: RepairPlan, contract: QoRContract, config: RunConfig) -> None:
        if plan.combined_l2 is None:
            raise ValueError("Checkpoint prediction requires a combined L2 evaluation")
        self.plan = plan
        self.contract = contract
        self.config = config

    def estimate(
        self,
        observation: FlowObservation,
        *,
        incumbent: IncumbentSelection | None,
    ) -> ValidityEstimate:
        slacks = self._observed_worst_slacks(observation)
        mean = min(slacks["setup"], slacks["hold"])
        uncertainty = max(
            [action.uncertainty_ps for action in self.plan.actions] or [10.0],
            default=10.0,
        )
        information = min(max(observation.qor.get("information_completion", 0.25), 0.0), 1.0)
        sigma = max(1.0, uncertainty * (1.5 - 0.5 * information))
        distribution = DistributionEstimate(
            mean=mean,
            p05=mean - 1.645 * sigma,
            p50=mean,
            p95=mean + 1.645 * sigma,
            confidence=min(0.95, 0.25 + 0.5 * information),
            sample_count=0,
            model_version=_MODEL_VERSION,
        )
        probability_valid = _normal_cdf(mean / sigma)
        probability_better = None
        if incumbent is not None:
            incumbent_mean = min(
                incumbent.ordered_objective_values["higher_min_setup_margin"],
                incumbent.ordered_objective_values["higher_min_hold_margin"],
            )
            probability_better = _normal_cdf((mean - incumbent_mean) / sigma)
        base_threshold = self.config.models.early_stop_probability
        # Without a verified incumbent, stopping must be substantially harder to trigger.
        threshold = base_threshold if incumbent is not None else base_threshold * 0.25
        return ValidityEstimate(
            distribution=distribution,
            probability_valid=probability_valid,
            probability_better_than_incumbent=probability_better,
            threshold=threshold,
        )

    def _observed_worst_slacks(self, observation: FlowObservation) -> dict[str, float]:
        predicted = {
            check: min(
                metrics.wns_ps
                for checks in self.plan.combined_l2.timing.values()
                for name, metrics in checks.items()
                if name == check
            )
            for check in ("setup", "hold")
        }
        return {
            check: observation.qor.get(f"{check}_wns_ps", predicted[check])
            for check in ("setup", "hold")
        }


def _normal_cdf(value: float) -> float:
    return min(1.0, max(0.0, 0.5 * (1.0 + erf(value / sqrt(2.0)))))
