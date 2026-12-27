"""M7 company-private ISF mapping preflight commands."""

from __future__ import annotations

from pathlib import Path

import typer

from pact_eco.cli_m5 import _print
from pact_eco.orchestration.mapping import load_isf_mapping, validate_isf_mapping


def register_m7(orchestrator_app: typer.Typer) -> None:
    @orchestrator_app.command("mapping-check")
    def mapping_check(
        mapping: Path = typer.Option(..., exists=True, dir_okay=False, readable=True),
    ) -> None:
        """Validate mapping completeness locally without network access or job submission."""

        pack = load_isf_mapping(mapping)
        _print(validate_isf_mapping(pack))
