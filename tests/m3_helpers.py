from __future__ import annotations

from pact_eco.models.config import RunConfig


def config_with(config: RunConfig, **sections) -> RunConfig:
    raw = config.model_dump(mode="python")
    for section, updates in sections.items():
        raw[section].update(updates)
    return RunConfig.model_validate(raw)
