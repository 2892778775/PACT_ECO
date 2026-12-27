"""Deterministic synthetic risk adapter; this is not a trained AI model."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pact_eco.models.risk import (
    RiskAssessment,
    RiskDecision,
    RiskDomain,
    RiskFeatureVector,
    RiskGate,
    RiskGatePolicy,
    RiskReport,
)
from pact_eco.utils.ids import stable_id

if TYPE_CHECKING:
    from pact_eco.models.action import ChangeSet
    from pact_eco.models.manifest import DesignManifest
    from pact_eco.models.orchestration import FlowObservation
    from pact_eco.models.qor import PlanEvaluation


class MockRiskAdapter:
    """Evaluate explicit synthetic features or transparent action heuristics."""

    def __init__(self, policy: RiskGatePolicy) -> None:
        self.policy = policy

    def evaluate(
        self,
        *,
        trial_id: str,
        gate: RiskGate,
        attempt: int,
        design: DesignManifest,
        change_set: ChangeSet,
        evaluation: PlanEvaluation,
        observation: FlowObservation | None = None,
    ) -> RiskReport:
        features = self._features(gate, design, change_set, evaluation)
        observed_drc = self._observed_drc(gate, observation)
        if observed_drc:
            features = features.model_copy(update={
                "physical_drc_risk": max(features.physical_drc_risk, 1.0)
            })
        scores: dict[RiskDomain, float] = {
            "physical_drc": features.physical_drc_risk,
            "static_ir": features.static_ir_drop_risk,
            "dynamic_ir": features.dynamic_ir_drop_risk,
        }
        versions = self.model_versions
        assessments = [
            self._assessment(
                domain,
                score,
                features.confidence,
                versions[domain],
                observed_drc if domain == "physical_drc" else None,
            )
            for domain, score in scores.items()
        ]
        decision = self._overall_decision(assessments)
        reasons = [
            reason
            for assessment in assessments
            if assessment.decision != "continue"
            for reason in assessment.reasons
        ] or ["All physical DRC and IR-drop risk scores are below the stop threshold."]
        return RiskReport(
            report_id=stable_id("risk", trial_id, gate, attempt, scores, features.confidence),
            trial_id=trial_id,
            gate=gate,
            attempt=attempt,
            mode=self.policy.mode,
            decision=decision,
            enforced=self.policy.mode == "enforce" and decision == "stop",
            reasons=reasons,
            assessments=assessments,
            model_versions=versions,
        )

    @property
    def model_versions(self) -> dict[str, str]:
        return {
            "physical_drc": self.policy.physical_drc_model_version,
            "static_ir": self.policy.static_ir_model_version,
            "dynamic_ir": self.policy.dynamic_ir_model_version,
        }

    def _features(
        self,
        gate: RiskGate,
        design: DesignManifest,
        change_set: ChangeSet,
        evaluation: PlanEvaluation,
    ) -> RiskFeatureVector:
        configured = design.risk_features
        if configured is not None:
            if gate == "after_route" and configured.post_route is not None:
                return configured.post_route.model_copy(deep=True)
            return configured.candidate.model_copy(deep=True)

        target_ids = {
            endpoint_id
            for action in change_set.actions
            for endpoint_id in action.target_endpoints
        }
        endpoints = [endpoint for endpoint in design.endpoints if endpoint.endpoint_id in target_ids]
        endpoints = endpoints or list(design.endpoints)
        congestion = max((endpoint.physical.congestion for endpoint in endpoints), default=0.0)
        action_risk = max((action.physical_risk for action in change_set.actions), default=0.0)
        reroute = max((action.predicted_costs.reroute_estimate_um for action in change_set.actions), default=0.0)
        physical = min(1.0, 0.45 * congestion + 0.35 * action_risk + 0.2 * min(1.0, reroute / 100.0))
        side_effects = evaluation.side_effects
        static_ir = min(
            1.0,
            0.55 * min(1.0, side_effects.total_power_increase_pct / 5.0)
            + 0.25 * min(1.0, side_effects.dynamic_power_increase_pct / 5.0)
            + 0.20 * physical,
        )
        dynamic_ir = min(
            1.0,
            0.60 * static_ir
            + 0.25 * physical
            + 0.15 * min(1.0, side_effects.displacement_um / 20.0),
        )
        return RiskFeatureVector(
            physical_drc_risk=physical,
            static_ir_drop_risk=static_ir,
            dynamic_ir_drop_risk=dynamic_ir,
            confidence=0.9 if gate == "after_route" else 0.8,
            feature_version="transparent-synthetic-action-heuristic-v1",
        )

    def _assessment(
        self,
        domain: RiskDomain,
        score: float,
        confidence: float,
        model_version: str,
        observed_drc: int | None,
    ) -> RiskAssessment:
        if confidence < self.policy.min_confidence:
            decision: RiskDecision = "abstain"
            reasons = [
                f"{domain} confidence {confidence:.2f} is below {self.policy.min_confidence:.2f}; "
                "retain the conventional implementation and signoff flow."
            ]
        elif score >= self.policy.stop_threshold:
            decision = "stop"
            reasons = [
                f"{domain} risk {score:.2f} reaches stop threshold {self.policy.stop_threshold:.2f}."
            ]
        else:
            decision = "continue"
            reasons = [
                f"{domain} risk {score:.2f} is below stop threshold {self.policy.stop_threshold:.2f}."
            ]
        if observed_drc:
            reasons.append(f"Post-route observation reports {observed_drc} new physical DRC violation(s).")
        return RiskAssessment(
            domain=domain,
            risk_score=score,
            confidence=confidence,
            decision=decision,
            reasons=reasons,
            model_version=model_version,
            threshold=self.policy.stop_threshold,
            observed_violation_count=observed_drc,
        )

    @staticmethod
    def _overall_decision(assessments: list[RiskAssessment]) -> RiskDecision:
        if any(assessment.decision == "stop" for assessment in assessments):
            return "stop"
        if any(assessment.decision == "abstain" for assessment in assessments):
            return "abstain"
        return "continue"

    @staticmethod
    def _observed_drc(gate: RiskGate, observation: FlowObservation | None) -> int:
        if gate != "after_route" or observation is None:
            return 0
        return max(0, int(observation.qor.get("new_drc_violations", 0.0)))
