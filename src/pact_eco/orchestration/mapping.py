"""Read-only validation of company-private ISF mapping completeness."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import ValidationError

from pact_eco.errors import ConfigError, config_error, diagnostic
from pact_eco.models.isf import ISFMappingPack

_REQUIRED_MAPPINGS = {
    "stage_map": ["ECO_APPLY", "LEGALIZE", "ROUTE", "EXTRACT", "SIGNOFF"],
    "metric_definitions": [
        "setup_wns_ps", "hold_wns_ps", "area_um2", "total_power_mw",
        "leakage_power_mw", "new_drc_violations", "change_set_fidelity_violation",
    ],
    "resource_costs": ["cpu_hours", "wall_minutes", "disk_gb", "real_licenses"],
    "recovery": ["cancel", "resume", "release", "reconciliation"],
    "exception_map": [
        "tool_execution", "timeout", "license_unavailable",
        "artifact_integrity", "terminal_unknown",
    ],
    "design_manifest": [
        "design_id", "baseline", "scenarios", "endpoints", "signoff", "redaction_policy",
    ],
    "artifact": ["backend", "retention", "cleanup", "process_ownership", "hash_verification"],
}


def load_isf_mapping(path: str | Path) -> ISFMappingPack:
    source = Path(path)
    try:
        raw = yaml.safe_load(source.read_text(encoding="utf-8"))
        return ISFMappingPack.model_validate(raw)
    except ValidationError as error:
        raise config_error(error, str(source)) from error
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise ConfigError(diagnostic(
            "PACT-CFG-301", f"Cannot load ISF mapping pack {source}: {error}",
            impact={"real_execution_allowed": False, "network_requests": 0}, owner="eda_admin",
        )) from error


def validate_isf_mapping(pack: ISFMappingPack) -> dict:
    """Report mapping gaps; never infer that a real adapter exists or may execute."""

    missing: set[str] = set()
    if _unconfigured(pack.secret_ref):
        missing.add("secret_ref")
    for section in ["tool_versions", "license_metrics"]:
        values = getattr(pack, section)
        if not values:
            missing.add(section)
        for key, value in values.items():
            if _unconfigured(value):
                missing.add(f"{section}.{key}")
    for section, required_keys in _REQUIRED_MAPPINGS.items():
        values = getattr(pack, section)
        if section == "artifact":
            values = values.model_dump(mode="python")
        for key in required_keys:
            if key not in values or _unconfigured(values[key]):
                missing.add(f"{section}.{key}")
    missing_items = sorted(missing)
    complete = not missing_items
    return {
        "mapping_id": pack.mapping_id,
        "adapter_api_version": pack.adapter_api_version,
        "environment": pack.environment,
        "status": "mapping_complete_adapter_pending" if complete else "incomplete",
        "configuration_complete": complete,
        "missing_items": missing_items,
        "adapter_implemented": False,
        "real_execution_allowed": False,
        "real_job_submitted": False,
        "network_requests": 0,
        "network_allowed_by_mapping": pack.allow_network,
        "mapping_declared_synthetic": pack.synthetic,
        "recommended_actions": [
            "Implement and approve the company-private adapter before enabling real execution."
            if complete else
            "Complete the listed mappings in a company-private pack; do not put secrets in this file."
        ],
        "synthetic": True,
    }


def _unconfigured(value: object) -> bool:
    return not isinstance(value, str) or not value.strip() or value.strip().upper().startswith("UNCONFIGURED")
