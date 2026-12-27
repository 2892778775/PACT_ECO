"""Shared strict Pydantic model configuration."""

from pydantic import BaseModel, ConfigDict


class PactModel(BaseModel):
    """Reject unknown fields and reject NaN/Infinity by default."""

    model_config = ConfigDict(
        extra="forbid",
        validate_assignment=True,
        allow_inf_nan=False,
        str_strip_whitespace=True,
    )


class SchemaModel(PactModel):
    schema_version: str = "2.2"
