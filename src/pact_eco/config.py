"""Strict YAML loading with field-level configuration diagnostics."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import ValidationError

from pact_eco.errors import ConfigError, config_error, diagnostic
from pact_eco.models.config import RunConfig
from pact_eco.models.contract import QoRContract


def _load_yaml(path: str | Path) -> tuple[Path, dict]:
    source = Path(path)
    try:
        raw = yaml.safe_load(source.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise ConfigError(
            diagnostic(
                "PACT-CFG-002",
                f"Cannot read YAML configuration: {source}",
                evidence={"source": str(source), "detail": str(error)},
                recommended_actions=["Check the file path, UTF-8 encoding, and YAML syntax."],
                owner="user",
            )
        ) from error
    if not isinstance(raw, dict):
        raise ConfigError(
            diagnostic(
                "PACT-CFG-003",
                f"Configuration root must be a mapping: {source}",
                recommended_actions=["Provide a YAML mapping matching the documented schema."],
                owner="user",
            )
        )
    return source, raw


def load_run_config(path: str | Path) -> RunConfig:
    source, raw = _load_yaml(path)
    try:
        return RunConfig.model_validate(raw)
    except ValidationError as error:
        raise config_error(error, str(source)) from error


def load_contract(path: str | Path) -> QoRContract:
    source, raw = _load_yaml(path)
    try:
        return QoRContract.model_validate(raw)
    except ValidationError as error:
        raise config_error(error, str(source)) from error


def dump_yaml(path: str | Path, data: dict) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        yaml.safe_dump(data, sort_keys=True, allow_unicode=True), encoding="utf-8", newline="\n"
    )
