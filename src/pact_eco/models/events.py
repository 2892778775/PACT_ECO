"""Stable diagnostics and deterministic run event schemas."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import Field, field_validator

from pact_eco.models.base import SchemaModel

ERROR_CODE = re.compile(
    r"^PACT-(CFG|CAP|DATA|ADAPTER|TOOL|RESOURCE|MODEL|STATE|VERIFY|UPGRADE)-\d{3}$"
)


class DiagnosticReport(SchemaModel):
    error_code: str
    summary: str
    run_id: str | None = None
    trial_id: str | None = None
    checkpoint: str | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)
    impact: dict[str, Any] = Field(default_factory=dict)
    recommended_actions: list[str] = Field(default_factory=list)
    recovery_command: str | None = None
    can_resume: bool = False
    owner: Literal["user", "platform", "eda_admin", "model_owner"]
    related_events: list[str] = Field(default_factory=list)

    @field_validator("error_code")
    @classmethod
    def stable_error_code(cls, value: str) -> str:
        if not ERROR_CODE.fullmatch(value):
            raise ValueError("error_code must use the stable PACT-<category>-NNN form")
        return value


class RunEvent(SchemaModel):
    event_id: str
    run_id: str
    trial_id: str | None = None
    sequence: int = Field(ge=0)
    timestamp: datetime
    event_type: str
    payload: dict[str, Any] = Field(default_factory=dict)
    synthetic: bool = True
