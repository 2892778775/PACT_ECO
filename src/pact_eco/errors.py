"""Stable errors and process exit-code mapping."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from pact_eco.models.events import DiagnosticReport

EXIT_INTERNAL = 1
EXIT_CONFIG = 2
EXIT_ADAPTER_NOT_CONFIGURED = 3
EXIT_VERIFIER_REJECT = 4


class PactError(Exception):
    """Base exception carrying an engineer-facing diagnostic."""

    exit_code = EXIT_INTERNAL

    def __init__(self, diagnostic: DiagnosticReport):
        super().__init__(diagnostic.summary)
        self.diagnostic = diagnostic


class ConfigError(PactError):
    exit_code = EXIT_CONFIG


class AdapterNotConfiguredError(PactError):
    exit_code = EXIT_ADAPTER_NOT_CONFIGURED


class VerifierRejectedError(PactError):
    exit_code = EXIT_VERIFIER_REJECT


class ToolExecutionError(PactError):
    pass


class ArtifactIntegrityError(PactError):
    pass


class ResourceError(PactError):
    pass


class SimulatedCrashError(PactError):
    pass


class StateTransitionError(PactError):
    pass


def diagnostic(
    error_code: str,
    summary: str,
    *,
    recommended_actions: list[str] | None = None,
    recovery_command: str | None = None,
    evidence: dict[str, Any] | None = None,
    **context: Any,
) -> DiagnosticReport:
    return DiagnosticReport(
        error_code=error_code,
        summary=summary,
        evidence=evidence or {},
        recommended_actions=recommended_actions or [],
        recovery_command=recovery_command,
        impact=context.pop("impact", {}),
        **context,
    )


def config_error(error: ValidationError, source: str) -> ConfigError:
    locations = [
        {
            "path": ".".join(str(part) for part in item["loc"]),
            "message": item["msg"],
            "type": item["type"],
        }
        for item in error.errors()
    ]
    return ConfigError(
        diagnostic(
            "PACT-CFG-001",
            f"Configuration validation failed for {source}.",
            evidence={"source": source, "errors": locations},
            recommended_actions=[
                "Correct the listed field paths; unknown and missing fields are rejected.",
                "Re-run the same command after validating the configuration.",
            ],
            impact={"operation": "not_started"},
            can_resume=False,
            owner="user",
        )
    )
