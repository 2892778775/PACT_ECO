"""M0 compatibility and temporal validation for versioned upgrades."""

from __future__ import annotations

from datetime import datetime, timezone

from pact_eco import PLATFORM_VERSION
from pact_eco.errors import ConfigError, diagnostic
from pact_eco.models.policy import EngineerOverride, PolicyPack


def _version(value: str) -> tuple[int, int, int]:
    return tuple(int(part) for part in value.split("."))


def validate_policy_pack(
    pack: PolicyPack,
    *,
    platform_version: str = PLATFORM_VERSION,
    available_capabilities: set[str] | None = None,
) -> None:
    missing = set(pack.compatibility.requires_capabilities) - (available_capabilities or set())
    incompatible = _version(pack.min_platform_version) > _version(platform_version)
    if missing or incompatible:
        raise ConfigError(
            diagnostic(
                "PACT-UPGRADE-001",
                "PolicyPack is incompatible with this platform or capability set.",
                evidence={
                    "pack_id": pack.pack_id,
                    "min_platform_version": pack.min_platform_version,
                    "platform_version": platform_version,
                    "missing_capabilities": sorted(missing),
                },
                recommended_actions=[
                    "Keep the current PolicyPack and resolve the listed compatibility gaps.",
                    "Activate a compatible pack only for new trials after dry-run validation.",
                ],
                owner="model_owner",
            )
        )


def validate_override_active(override: EngineerOverride, now: datetime) -> None:
    now = now.replace(tzinfo=now.tzinfo or timezone.utc)
    expires_at = override.application.expires_at
    expires_at = expires_at.replace(tzinfo=expires_at.tzinfo or timezone.utc)
    if override.revoked or now >= expires_at:
        raise ConfigError(
            diagnostic(
                "PACT-UPGRADE-002",
                "EngineerOverride is expired or revoked and cannot be applied.",
                evidence={"override_id": override.override_id, "revoked": override.revoked},
                recommended_actions=["Create a new scoped override with fresh evidence and approval."],
                owner="user",
            )
        )
