"""M6 replay, PolicyPack, maintenance, and handoff commands."""

from __future__ import annotations

import json
from pathlib import Path

import typer

from pact_eco.cli_m5 import _print
from pact_eco.errors import ConfigError, diagnostic
from pact_eco.replay import ReplayService


def register_m6(app: typer.Typer) -> None:
    @app.command()
    def replay(
        history: Path | None = typer.Option(None, exists=True, dir_okay=False, readable=True),
        trace: Path | None = typer.Option(None, exists=True, dir_okay=False, readable=True),
        run_dirs: list[Path] | None = typer.Option(None, "--run", file_okay=False),
        policy: Path = typer.Option(Path("configs/default_run.yaml"), exists=True, dir_okay=False, readable=True),
        manifest: Path = typer.Option(Path("fixtures/design_basic.yaml"), exists=True, dir_okay=False, readable=True),
        contract: Path = typer.Option(Path("configs/default_contract.yaml"), exists=True, dir_okay=False, readable=True),
        ablation: str = typer.Option("warm-start"),
        output: Path | None = typer.Option(None, dir_okay=False),
    ) -> None:
        """Replay synthetic residuals, runs, or orchestration traces without side effects."""

        sources = int(history is not None) + int(trace is not None) + int(bool(run_dirs))
        if sources != 1:
            raise ConfigError(diagnostic(
                "PACT-CFG-203", "replay requires exactly one of --history, --trace, or --run.",
                recommended_actions=["Select one read-only replay source."], owner="user",
            ))
        from pact_eco.cli import _load_inputs

        design, qor_contract, config = _load_inputs(manifest, contract, policy)
        assert qor_contract is not None and config is not None
        service = ReplayService(design=design, contract=qor_contract, config=config)
        if history is not None:
            report = service.history(history, ablation=ablation)
        elif trace is not None:
            report = service.trace(trace)
        else:
            report = service.runs(run_dirs or [])
        if output is not None:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(
                json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8", newline="\n",
            )
        _print(report.model_dump(mode="json"))

    policy_app = typer.Typer(help="Validate, roll out, pin, promote, and roll back local PolicyPacks.")
    app.add_typer(policy_app, name="policy")

    def load_pack(path: Path):
        import yaml
        from pydantic import ValidationError
        from pact_eco.models.policy import PolicyPack
        from pact_eco.errors import config_error

        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
            return PolicyPack.model_validate(raw)
        except ValidationError as error:
            raise config_error(error, str(path)) from error
        except (OSError, ValueError, yaml.YAMLError) as error:
            raise ConfigError(diagnostic(
                "PACT-UPGRADE-212", f"Cannot load PolicyPack {path}: {error}", owner="user",
            )) from error

    def manager(registry: Path):
        from pact_eco.policy_center import PolicyPackManager
        return PolicyPackManager(registry, allow_network=False)

    @policy_app.command("check")
    def policy_check(
        pack_file: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True),
        registry: Path = typer.Option(Path("runs/policy"), file_okay=False),
    ) -> None:
        """Validate schema, capabilities, local content, and SHA-256 checksum."""

        _print(manager(registry).check(load_pack(pack_file), pack_file.parent))

    @policy_app.command("activate")
    def policy_activate(
        pack_file: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True),
        mode: str | None = typer.Option(None),
        registry: Path = typer.Option(Path("runs/policy"), file_okay=False),
    ) -> None:
        """Activate an immutable pack only as shadow or canary for new trials."""

        pack = load_pack(pack_file)
        selected = mode or pack.rollout.mode
        _print(manager(registry).activate(pack, pack_file.parent, mode=selected))

    @policy_app.command("pin")
    def policy_pin(
        trial_id: str = typer.Option(..., "--trial"),
        registry: Path = typer.Option(Path("runs/policy"), file_okay=False),
    ) -> None:
        """Return and persist the immutable policy selection for one trial."""

        _print(manager(registry).pin_for_trial(trial_id).model_dump(mode="json"))

    @policy_app.command("promote")
    def policy_promote(
        pack_id: str = typer.Argument(...),
        after_canary: bool = typer.Option(False, "--after-canary"),
        run_dirs: list[Path] | None = typer.Option(None, "--run", file_okay=False),
        registry: Path = typer.Option(Path("runs/policy"), file_okay=False),
    ) -> None:
        """Promote after shadow review or sufficient recorded canary metrics."""

        from pact_eco.metrics.report import RunMetrics
        from pact_eco.models.trial import RunSummary

        service = manager(registry)
        for run_dir in run_dirs or []:
            summary = RunSummary.model_validate_json((run_dir / "summary.json").read_text(encoding="utf-8"))
            metrics = RunMetrics.model_validate_json((run_dir / "metrics.json").read_text(encoding="utf-8"))
            for trial_id in summary.trial_ids:
                service.record_canary(trial_id, {
                    "closure_at_1": trial_id == summary.accepted_trial_id and metrics.closure_at_1,
                    "residual_mae_ps": metrics.residual_mae_ps,
                    "run_id": summary.run_id,
                })
        _print(service.promote(pack_id, after_canary=after_canary))

    @policy_app.command("rollback")
    def policy_rollback(
        to: str = typer.Option(...),
        registry: Path = typer.Option(Path("runs/policy"), file_okay=False),
    ) -> None:
        """Restore a registered version for subsequent trials without changing old pins."""

        _print(manager(registry).rollback(to))

    @policy_app.command("status")
    def policy_status(registry: Path = typer.Option(Path("runs/policy"), file_okay=False)) -> None:
        """Show active, candidate, canary, and immutable trial-pin state."""

        _print(manager(registry).status())

    @app.command("support-bundle")
    def support_bundle(
        run_dir: Path = typer.Option(..., "--run", file_okay=False),
        output: Path = typer.Option(..., "--out", dir_okay=False),
        max_mb: float | None = typer.Option(None),
    ) -> None:
        """Create a redacted, size-limited ZIP without private truth or raw databases."""

        from pact_eco.config import load_run_config
        from pact_eco.ops.maintenance import SupportBundleManager

        config = load_run_config(run_dir / "config.resolved.yaml")
        limit = max_mb if max_mb is not None else config.ux.support_bundle_max_mb
        _print(SupportBundleManager(run_dir, max_size_mb=limit).create(output))

    @app.command("gc")
    def gc(
        run_dir: Path = typer.Option(..., "--run", file_okay=False),
        apply: bool = typer.Option(False, "--apply"),
        retention_days: int | None = typer.Option(None, min=0),
    ) -> None:
        """Preview temporary-artifact cleanup by default; apply only explicit expired candidates."""

        from pact_eco.config import load_run_config
        from pact_eco.ops.maintenance import RetentionGC

        config = load_run_config(run_dir / "config.resolved.yaml")
        policy = config.resources
        if retention_days is not None:
            policy = policy.model_copy(update={"retention_days": retention_days})
        _print(RetentionGC(run_dir, policy).run(apply=apply).model_dump(mode="json"))

    handoff_app = typer.Typer(help="Export a sanitized, reproducible synthetic integration package.")
    app.add_typer(handoff_app, name="handoff")

    @handoff_app.command("export")
    def handoff_export(
        output: Path = typer.Option(..., "--out", file_okay=False),
    ) -> None:
        """Export allowlisted source, tests, synthetic fixtures, manifests, and hashes."""

        from pact_eco.ops.handoff import HandoffExporter
        _print(HandoffExporter(Path.cwd()).export(output))
