from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest

from pact_eco.adapters.mock_dmsa import load_design_manifest
from pact_eco.config import load_contract, load_run_config
from pact_eco.dmsa.action_templates import load_action_templates
from pact_eco.models.manifest import DesignManifest
from pact_eco.planner.portfolio import build_repair_plan

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def project_root() -> Path:
    return ROOT


@pytest.fixture(scope="session")
def run_config():
    return load_run_config(ROOT / "configs/default_run.yaml")


@pytest.fixture(scope="session")
def contract():
    return load_contract(ROOT / "configs/default_contract.yaml")


@pytest.fixture(scope="session")
def action_templates():
    return load_action_templates(ROOT / "configs/trial_templates.yaml")


@pytest.fixture()
def basic_design():
    return load_design_manifest(ROOT / "fixtures/design_basic.yaml")


def plan_for(design, config, qor_contract, templates, template_name="default"):
    return build_repair_plan(
        design, qor_contract, config, templates, template_name=template_name
    )


def validated_copy(design: DesignManifest) -> DesignManifest:
    return DesignManifest.model_validate(deepcopy(design.model_dump(mode="python")))
