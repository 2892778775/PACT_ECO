"""Environment-neutral company-private ISF mapping pack schema."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from pact_eco.models.base import PactModel, SchemaModel


class ISFArtifactMapping(PactModel):
    backend: str = Field(min_length=1)
    retention: str = Field(min_length=1)
    cleanup: str = Field(min_length=1)
    process_ownership: str = Field(min_length=1)
    hash_verification: str = Field(min_length=1)


class ISFMappingPack(SchemaModel):
    mapping_id: str = Field(min_length=1)
    adapter_api_version: Literal["1.0"] = "1.0"
    environment: Literal["local_example", "company_private"]
    synthetic: bool
    secret_ref: str = Field(min_length=1)
    allow_network: bool = False
    tool_versions: dict[str, str]
    license_metrics: dict[str, str]
    metric_definitions: dict[str, str]
    resource_costs: dict[str, str]
    stage_map: dict[str, str]
    artifact: ISFArtifactMapping
    recovery: dict[str, str]
    exception_map: dict[str, str]
    design_manifest: dict[str, str]

    @model_validator(mode="after")
    def synthetic_examples_cannot_enable_network(self) -> "ISFMappingPack":
        if self.synthetic and self.allow_network:
            raise ValueError("A synthetic mapping example cannot enable network access")
        return self
