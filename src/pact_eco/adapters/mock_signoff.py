"""Synthetic full-scenario signoff. This adapter never sets a trial verdict."""

from __future__ import annotations

from pact_eco.adapters.mock_implementation import ImplementationDB
from pact_eco.adapters.mock_truth import MockTruth
from pact_eco.models.contract import QoRContract
from pact_eco.models.manifest import DesignManifest
from pact_eco.models.qor import SignoffResult, TimingMetrics
from pact_eco.utils.ids import stable_id
from pact_eco.verifier.common import metric_definitions_hash, scenario_set_hash


class MockSignoffAdapter:
    def __init__(self, design: DesignManifest, truth: MockTruth) -> None:
        self.design = design
        self.truth = truth

    def run_full_signoff(self, implementation_db: ImplementationDB, contract: QoRContract) -> SignoffResult:
        predicted = implementation_db.predicted_evaluation
        slacks = {
            endpoint: {
                scenario: slack.model_copy(deep=True)
                for scenario, slack in scenario_values.items()
            }
            for endpoint, scenario_values in predicted.predicted_slacks.items()
        }
        for endpoint_id, scenario_values in self.truth.hidden_signoff_slacks.items():
            if endpoint_id not in slacks:
                raise ValueError(f"Mock truth references unknown endpoint {endpoint_id}")
            for scenario, hidden in scenario_values.items():
                if scenario not in self.design.active_scenarios:
                    raise ValueError(f"Mock truth references inactive scenario {scenario}")
                slacks[endpoint_id][scenario] = hidden.model_copy(deep=True)
        if implementation_db.rescue_succeeded and implementation_db.rescue_target_check:
            check = implementation_db.rescue_target_check
            slacks = {
                endpoint: {
                    scenario: slack.model_copy(update={
                        check: getattr(slack, check) + self.truth.rescue_signoff_gain_ps
                    })
                    for scenario, slack in scenario_values.items()
                }
                for endpoint, scenario_values in slacks.items()
            }
        timing = {
            scenario: {
                check: TimingMetrics.from_slacks(
                    [getattr(slacks[endpoint][scenario], check) for endpoint in slacks],
                    getattr(contract.hard_constraints, check).margin_ps,
                )
                for check in ("setup", "hold")
            }
            for scenario in self.design.active_scenarios
        }
        side_effects = (self.truth.signoff_side_effects or predicted.side_effects).model_copy(
            update={"eco_flow_count": implementation_db.rescue_count + 1}
        )
        return SignoffResult(
            signoff_id=stable_id("signoff", implementation_db.job_id, contract.content_hash),
            trial_id=implementation_db.trial_id,
            complete=True,
            scenario_set_hash=scenario_set_hash(self.design),
            metric_definitions_hash=metric_definitions_hash(contract),
            predicted_slacks=slacks,
            timing=timing,
            side_effects=side_effects.model_copy(deep=True),
            tool_provenance={
                "adapter": "mock_signoff",
                "tool": "synthetic_full_scenario_engine",
                "version": "1.0.0",
                "implementation_job": implementation_db.job_id,
            },
            synthetic=True,
        )
