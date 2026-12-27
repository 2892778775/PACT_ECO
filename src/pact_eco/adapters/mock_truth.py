"""Private Mock truth loader. Planner code must never import this module."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import Field, ValidationError

from pact_eco.errors import ConfigError, config_error, diagnostic
from pact_eco.models.action import ActionType
from pact_eco.models.base import PactModel
from pact_eco.models.manifest import ScenarioSlacks
from pact_eco.models.qor import QoRSideEffects


class MockTruth(PactModel):
    hidden_signoff_slacks: dict[str, dict[str, ScenarioSlacks]] = {}
    signoff_side_effects: QoRSideEffects | None = None
    implementation_failure: Literal[
        "buffer_legalization_failure", "route_failure", "extraction_failure"
    ] | None = None
    substitution_action_types: list[ActionType] = []
    crash_at_checkpoint: Literal[
        "after_apply", "after_legalization", "after_route", "after_extraction"
    ] | None = None
    implementation_residual_ps: float = 0.0
    hold_residual_ps: float = 0.0
    terminal_unknown: bool = False
    checkpoint_side_effects: dict[str, QoRSideEffects] = {}
    checkpoint_wns: dict[str, dict[str, float]] = {}
    rescue_residual_ps: float = Field(default=0.0, ge=0.0)
    rescue_outcome: Literal["success", "failure"] = "success"
    rescue_signoff_gain_ps: float = 0.0
    rescue_cpu_hours: float = Field(default=0.01, ge=0.0)
    rescue_wall_minutes: float = Field(default=0.1, ge=0.0)
    rescue_disk_gb: float = Field(default=0.005, ge=0.0)
    crash_during_rescue: bool = False


def load_mock_truth(path: str | Path) -> MockTruth:
    """Load private truth only at the Mock execution/signoff trust boundary."""

    source = Path(path)
    try:
        raw = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            raise ValueError("design fixture must be a mapping")
        return MockTruth.model_validate(raw.get("mock_truth") or {})
    except ValidationError as error:
        raise config_error(error, f"{source}#mock_truth") from error
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise ConfigError(
            diagnostic(
                "PACT-DATA-005",
                f"Cannot load Mock truth from {source}: {error}",
                recommended_actions=["Use a valid synthetic fixture; never inject company signoff data."],
                owner="user",
            )
        ) from error
