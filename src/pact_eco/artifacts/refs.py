"""Opaque artifact reference; Core never interprets its locator."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from pact_eco.models.base import PactModel, SchemaModel


class RetentionPolicy(PactModel):
    retain_until: datetime | None = None
    protected: bool = False


class ArtifactRef(SchemaModel):
    schema_version: str = "1.0"
    artifact_id: str
    artifact_type: Literal[
        "baseline", "change_set", "checkpoint", "rc_db", "signoff_report", "log"
    ]
    backend: Literal["local", "isf"]
    locator: str
    hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(ge=0)
    confidentiality: Literal["synthetic", "internal", "restricted"]
    retention: RetentionPolicy = RetentionPolicy()
