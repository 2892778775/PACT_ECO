from __future__ import annotations

from pathlib import Path

from pact_eco.adapters.mock_truth import load_mock_truth
from pact_eco.models.config import RunConfig
from pact_eco.runner import MockRunEngine

ROOT = Path(__file__).resolve().parents[1]


def engine_for(design, contract, config, templates, truth, output_root, backend=None, orchestrator_factory=None):
    if backend:
        raw = config.model_dump(mode="python")
        raw["run"]["execution_backend"] = backend
        config = RunConfig.model_validate(raw)
    return MockRunEngine(
        design=design,
        contract=contract,
        config=config,
        templates=templates,
        truth=truth,
        output_root=output_root,
        orchestrator_factory=orchestrator_factory,
    )


def basic_truth():
    return load_mock_truth(ROOT / "fixtures/design_basic.yaml")
