"""Planner-visible Mock DMSA adapter; hidden signoff truth is intentionally absent."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import ValidationError

from pact_eco.dmsa.candidates import CandidateBatch, CandidateGenerator
from pact_eco.dmsa.combined_plan import CombinedPlanEvaluator
from pact_eco.errors import config_error
from pact_eco.models.action import ChangeSet, ECOAction
from pact_eco.models.config import RunConfig
from pact_eco.models.contract import QoRContract
from pact_eco.models.manifest import DesignManifest, HealthReport
from pact_eco.models.qor import PlanEvaluation
from pact_eco.models.trial import RepairPlan, TrialConfig
from pact_eco.utils.ids import stable_digest, stable_id


def load_design_manifest(path: str | Path) -> DesignManifest:
    """Load only Planner-visible data; mock_truth is discarded at the trust boundary."""

    source = Path(path)
    try:
        raw = yaml.safe_load(source.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("design manifest must be a mapping")
        raw.pop("mock_truth", None)
        return DesignManifest.model_validate(raw)
    except ValidationError as error:
        raise config_error(error, str(source)) from error
    except (OSError, ValueError, yaml.YAMLError) as error:
        from pact_eco.errors import ConfigError, diagnostic

        raise ConfigError(
            diagnostic(
                "PACT-DATA-001",
                f"Cannot load synthetic design manifest: {error}",
                recommended_actions=["Check YAML syntax and the synthetic fixture path."],
                owner="user",
            )
        ) from error


class MockDMSAAdapter:
    def __init__(
        self,
        design: DesignManifest,
        contract: QoRContract,
        config: RunConfig,
        templates: list,
        plan_id: str,
        warm_start=None,
    ) -> None:
        self.design = design
        self.contract = contract
        self.config = config
        self.templates = templates
        self.plan_id = plan_id
        self.generator = CandidateGenerator(design, contract, config, templates, plan_id)
        self.generator.warm_start = warm_start
        self.evaluator = CombinedPlanEvaluator(design, contract, config)
        self.last_batch: CandidateBatch | None = None

    def discover_capabilities(self, manifest: DesignManifest) -> dict:
        return manifest.capabilities.model_dump(mode="json")

    def validate_baseline(self, manifest: DesignManifest) -> HealthReport:
        issues: list[str] = []
        if not manifest.endpoints:
            issues.append("No synthetic endpoints were provided")
        if manifest.baseline.baseline_id == "":
            issues.append("baseline_id is empty")
        return HealthReport(
            healthy=not issues,
            issues=issues,
            recommendations=[] if not issues else ["Provide a complete synthetic baseline fixture."],
            synthetic=True,
        )

    def extract_baseline_features(self, manifest: DesignManifest) -> dict:
        return {
            "design_id": manifest.design_id,
            "baseline_id": manifest.baseline.baseline_id,
            "scenarios": manifest.active_scenarios,
            "endpoint_count": len(manifest.endpoints),
            "shared_groups": sorted({endpoint.shared_group for endpoint in manifest.endpoints}),
            "synthetic": True,
        }

    def generate_candidates(
        self, config: TrialConfig, priors: dict | None = None
    ) -> list[ECOAction]:
        # Priors are Planner-visible and optional in M1; no hidden truth is read.
        self.generator.trial_config = config
        self.evaluator.trial_config = config
        self.last_batch = self.generator.generate()
        return self.last_batch.actions

    def evaluate_candidate(self, action: ECOAction, fidelity: str) -> PlanEvaluation:
        return self.evaluator.evaluate([action], action.plan_id, fidelity)

    def evaluate_combined_plan(self, plan: RepairPlan, fidelity: str) -> PlanEvaluation:
        return self.evaluator.evaluate(plan.actions, plan.plan_id, fidelity)

    def export_change_set(self, plan: RepairPlan) -> ChangeSet:
        actions = sorted(plan.actions, key=lambda action: action.action_id)
        content_hash = stable_digest(
            plan.plan_id,
            [action.model_dump(mode="json", exclude={"score", "selection_reason"}) for action in actions],
        )
        return ChangeSet(
            change_set_id=stable_id("chg", plan.plan_id, content_hash),
            plan_id=plan.plan_id,
            actions=actions,
            content_hash=content_hash,
            synthetic=True,
        )

