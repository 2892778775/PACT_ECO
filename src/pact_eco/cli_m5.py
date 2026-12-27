"""M5 review, EngineerOverride, and design-local calibration commands."""

from __future__ import annotations

import json
from pathlib import Path

import typer
import yaml
from pydantic import ValidationError

from pact_eco.dmsa.action_templates import load_action_templates
from pact_eco.errors import ConfigError, config_error, diagnostic
from pact_eco.models.config import RunConfig
from pact_eco.models.policy import EngineerOverride
from pact_eco.models.trial import RepairPlan
from pact_eco.overrides.manager import OverrideManager
from pact_eco.planner.portfolio import build_repair_plan


def _print(data: dict) -> None:
    typer.echo(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True, default=str))


def _load_override(path: Path) -> EngineerOverride:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("EngineerOverride must be a mapping")
        return EngineerOverride.model_validate(raw)
    except ValidationError as error:
        raise config_error(error, str(path)) from error
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise ConfigError(
            diagnostic("PACT-UPGRADE-108", f"Cannot load EngineerOverride: {error}", owner="user")
        ) from error


def _active_plan(run_dir: Path | None, plan_id: str | None):
    if run_dir is None and plan_id is None:
        return None
    if run_dir is None or plan_id is None:
        raise ConfigError(
            diagnostic(
                "PACT-UPGRADE-109",
                "Active-plan operations require both --run and --plan.",
                recommended_actions=["Pass the run directory and plan_id returned by the plan command."],
                owner="user",
            )
        )
    from pact_eco.cli import _load_run_context

    design, contract, config, _, _ = _load_run_context(run_dir)
    path = run_dir / "plans" / f"{plan_id}.json"
    try:
        plan = RepairPlan.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValidationError) as error:
        raise ConfigError(
            diagnostic(
                "PACT-UPGRADE-110",
                f"Cannot load active RepairPlan: {error}",
                evidence={"plan_id": plan_id},
                owner="user",
            )
        ) from error
    return design, contract, config, plan, path


def _recheck_active_plan(context, manager: OverrideManager, templates: Path, event_id: str) -> dict:
    design, contract, config, plan, original_path = context
    raw = config.model_dump(mode="python")
    raw["history"]["enabled"] = True
    raw["history"]["override_dir"] = str(manager.root)
    try:
        config = RunConfig.model_validate(raw)
    except ValidationError as error:
        raise config_error(error, "active-plan history override configuration") from error
    rechecked = build_repair_plan(
        design,
        contract,
        config,
        load_action_templates(templates),
        template_name=plan.config_source,
        identity=(plan.run_id, plan.trial_id, plan.plan_id),
    )
    path = original_path.parent / f"{plan.plan_id}.recheck-{event_id}.json"
    path.write_text(
        json.dumps(rechecked.model_dump(mode="json"), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return {
        "performed": True,
        "plan_id": rechecked.plan_id,
        "plan_path": str(path),
        "l1_passed": rechecked.combined_l1.passed if rechecked.combined_l1 else None,
        "l2_passed": rechecked.combined_l2.passed if rechecked.combined_l2 else None,
        "abstained": rechecked.abstained,
        "abstain_reasons": rechecked.abstain_reasons,
        "warm_start": rechecked.warm_start.model_dump(mode="json") if rechecked.warm_start else None,
    }


def register_m5(app: typer.Typer) -> None:
    override_app = typer.Typer(help="Validate, preview, apply, and revoke engineer corrections.")
    calibrate_app = typer.Typer(help="Commit applied corrections as design-local calibration.")
    app.add_typer(override_app, name="override")
    app.add_typer(calibrate_app, name="calibrate")

    @app.command()
    def review(
        run_dir: Path = typer.Option(..., "--run", file_okay=False),
        plan_id: str = typer.Option(..., "--plan"),
    ) -> None:
        """Review candidate predictions, QoR side effects, and history evidence."""

        context = _active_plan(run_dir, plan_id)
        assert context is not None
        _, _, _, plan, _ = context
        _print({
            "plan_id": plan.plan_id,
            "run_id": plan.run_id,
            "trial_id": plan.trial_id,
            "abstained": plan.abstained,
            "selected_action_ids": [action.action_id for action in plan.actions],
            "candidates": [
                {
                    "action_id": action.action_id,
                    "action_type": action.action_type.value,
                    "target_group": action.target_group,
                    "target_check": action.target_check,
                    "predicted_effects": action.predicted_effects,
                    "prediction_interval": action.prediction_interval.model_dump(mode="json"),
                    "predicted_costs": action.predicted_costs.model_dump(mode="json"),
                    "physical_risk": action.physical_risk,
                    "selection_reason": action.selection_reason,
                }
                for action in plan.candidate_actions
            ],
            "qor_side_effects": plan.combined_l2.side_effects.model_dump(mode="json") if plan.combined_l2 else {},
            "history_evidence": plan.warm_start.model_dump(mode="json") if plan.warm_start else {
                "enabled": False, "source": "global_default", "default_trial_required": True, "synthetic": True
            },
            "synthetic": True,
        })

    @override_app.command("check")
    def override_check(
        override_file: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True),
        override_dir: Path = typer.Option(Path("runs/overrides"), "--override-dir", file_okay=False),
    ) -> None:
        """Validate approval, scope, effect, and expiry without applying the override."""

        override = _load_override(override_file)
        OverrideManager(override_dir).validate(override)
        _print({
            "status": "valid",
            "override_id": override.override_id,
            "applied": False,
            "use_count": override.use_count,
            "global_model_changed": False,
            "contract_changed": False,
            "synthetic": True,
        })

    @override_app.command("apply")
    def override_apply(
        override_file: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True),
        dry_run: bool = typer.Option(False, "--dry-run"),
        override_dir: Path = typer.Option(Path("runs/overrides"), "--override-dir", file_okay=False),
        run_dir: Path | None = typer.Option(None, "--run", file_okay=False),
        plan_id: str | None = typer.Option(None, "--plan"),
        templates: Path = typer.Option(Path("configs/trial_templates.yaml"), exists=True, dir_okay=False, readable=True),
    ) -> None:
        """Preview or apply a correction, with an actual L2 recheck for an active plan."""

        override = _load_override(override_file)
        manager = OverrideManager(override_dir)
        context = _active_plan(run_dir, plan_id)
        if dry_run:
            _print(manager.dry_run(
                override,
                plan=context[3] if context else None,
                design=context[0] if context else None,
            ))
            return
        report = manager.apply(override)
        if context is not None and override.application.mode == "new_candidates_and_recheck_active_plan":
            report["l2_recheck"] = _recheck_active_plan(context, manager, templates, override.override_id)
        _print(report)

    @override_app.command("revoke")
    def override_revoke(
        override_id: str = typer.Argument(...),
        override_dir: Path = typer.Option(Path("runs/overrides"), "--override-dir", file_okay=False),
        run_dir: Path | None = typer.Option(None, "--run", file_okay=False),
        plan_id: str | None = typer.Option(None, "--plan"),
        templates: Path = typer.Option(Path("configs/trial_templates.yaml"), exists=True, dir_okay=False, readable=True),
    ) -> None:
        """Revoke a correction, preserve its audit trail, and optionally recheck a plan."""

        manager = OverrideManager(override_dir)
        context = _active_plan(run_dir, plan_id)
        report = manager.revoke(override_id)
        if context is not None:
            report["l2_recheck"] = _recheck_active_plan(context, manager, templates, "revoke-" + override_id)
        _print(report)

    @calibrate_app.command("commit")
    def calibrate_commit(
        from_override: str = typer.Option(..., "--from-override"),
        scope: str = typer.Option("design"),
        override_dir: Path = typer.Option(Path("runs/overrides"), "--override-dir", file_okay=False),
    ) -> None:
        """Persist an applied residual correction only for its declared design."""

        if scope != "design":
            raise ConfigError(
                diagnostic(
                    "PACT-UPGRADE-111",
                    "M5 calibration supports only --scope design.",
                    recommended_actions=["Use --scope design; global model updates are not permitted."],
                    impact={"global_model_changed": False},
                    owner="user",
                )
            )
        calibration = OverrideManager(override_dir).commit_calibration(from_override)
        _print({
            "status": "committed",
            "calibration": calibration.model_dump(mode="json"),
            "global_model_changed": False,
            "synthetic": True,
        })
