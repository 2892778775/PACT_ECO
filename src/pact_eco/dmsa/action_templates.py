"""Versioned built-in action-template loading."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import ValidationError

from pact_eco.errors import ConfigError, config_error, diagnostic
from pact_eco.models.action import ActionTemplate


def load_action_templates(path: str | Path) -> list[ActionTemplate]:
    source = Path(path)
    try:
        raw = yaml.safe_load(source.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or not isinstance(raw.get("templates"), list):
            raise ValueError("action template file must contain a templates list")
        templates = [ActionTemplate.model_validate(item) for item in raw["templates"]]
    except ValidationError as error:
        raise config_error(error, str(source)) from error
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise ConfigError(
            diagnostic(
                "PACT-CFG-007",
                f"Cannot load action templates from {source}: {error}",
                recommended_actions=["Check the template YAML structure and retry plan generation."],
                owner="user",
            )
        ) from error
    ids = [template.template_id for template in templates]
    if len(ids) != len(set(ids)):
        raise ValueError("action template IDs must be unique")
    return sorted(templates, key=lambda template: template.template_id)
