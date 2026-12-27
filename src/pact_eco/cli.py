"""PACT-ECO M0-M6 workflows and M7 company-onboarding preflight CLI."""

from __future__ import annotations

import json
from pathlib import Path

import typer
import yaml
from pydantic import ValidationError

from pact_eco import SPEC_VERSION, __version__
from pact_eco.adapters.mock_dmsa import load_design_manifest
from pact_eco.adapters.mock_truth import MockTruth, load_mock_truth
from pact_eco.config import load_contract, load_run_config
from pact_eco.dmsa.action_templates import load_action_templates
from pact_eco.errors import (
    AdapterNotConfiguredError,
    ConfigError,
    PactError,
    StateTransitionError,
    VerifierRejectedError,
    config_error,
    diagnostic,
)
from pact_eco.models.config import RunConfig
from pact_eco.models.manifest import DesignManifest
from pact_eco.models.orchestration import FlowRequest, FlowStageSpec
from pact_eco.models.qor import SignoffResult, TimingMetrics
from pact_eco.models.trial import RepairPlan, RunSummary, TrialRecord
from pact_eco.ops.recovery import JournalStore, RunJournal
from pact_eco.orchestration.contract_tests import exercise_orchestrator_contract
from pact_eco.orchestration.local import LocalOrchestrator
from pact_eco.orchestration.mock_isf import MockISFAdapter
from pact_eco.orchestration.isf import ISFOrchestratorAdapter
from pact_eco.planner.portfolio import build_repair_plan
from pact_eco.resources.estimator import ResourceEstimator
from pact_eco.runner import MockRunEngine, RunExecution
from pact_eco.utils.jsonl import read_jsonl
from pact_eco.verifier.rollback import RollbackManager
from pact_eco.verifier.verifier import IndependentVerifier

app = typer.Typer(
    name="pact-eco",
    help="Synthetic timing ECO closure (M0-M6) and read-only M7 ISF preflight.",
    no_args_is_help=True,
    add_completion=False,
)
orchestrator_app = typer.Typer(help="Inspect and test environment-neutral orchestration contracts.")
app.add_typer(orchestrator_app, name="orchestrator")


def _print(data: dict) -> None:
    typer.echo(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True, default=str))


def _load_inputs(manifest: Path, contract: Path | None, config: Path | None):
    design = load_design_manifest(manifest)
    qor_contract = load_contract(contract) if contract else None
    run_config = load_run_config(config) if config else None
    if qor_contract:
        _validate_contract_design(design, qor_contract)
    return design, qor_contract, run_config


def _validate_contract_design(design: DesignManifest, contract) -> None:
    if contract.units != design.units:
        raise ConfigError(
            diagnostic(
                "PACT-CFG-004",
                "Design and QoRContract units do not match.",
                recommended_actions=["Use one versioned unit convention before planning."],
                owner="user",
            )
        )
    if isinstance(contract.scope.scenarios, list):
        expected = set(design.active_scenarios)
        if set(contract.scope.scenarios) != expected:
            raise ConfigError(
                diagnostic(
                    "PACT-CFG-005",
                    "QoRContract scenario set does not match all active design scenarios.",
                    evidence={
                        "contract_scenarios": sorted(contract.scope.scenarios),
                        "active_scenarios": sorted(expected),
                    },
                    recommended_actions=["Align the scenario set; no active scenario may be skipped."],
                    owner="user",
                )
            )


def _require_mock(adapter: str) -> None:
    if adapter != "mock":
        raise AdapterNotConfiguredError(
            diagnostic(
                "PACT-CAP-001",
                f"Adapter '{adapter}' is not configured in the local M0-M2 build.",
                evidence={"requested_adapter": adapter, "available_adapters": ["mock"]},
                recommended_actions=[
                    "Use --adapter mock for synthetic planning.",
                    "Configure a company-approved real adapter in the applicable later milestone.",
                ],
                impact={"operation": "not_started", "synthetic_results": False},
                owner="eda_admin",
            )
        )


@app.command()
def doctor(
    manifest: Path = typer.Option(..., exists=True, dir_okay=False, readable=True),
    adapter: str = typer.Option("mock"),
    config: Path | None = typer.Option(None, exists=True, dir_okay=False, readable=True),
) -> None:
    """Validate environment, manifest, optional resources, and adapter capabilities."""

    _require_mock(adapter)
    design, _, run_config = _load_inputs(manifest, None, config)
    issues = []
    if not design.endpoints:
        issues.append("No synthetic endpoints were provided")
    if not design.baseline.baseline_id:
        issues.append("baseline_id is empty")
    if issues:
        raise ConfigError(
            diagnostic(
                "PACT-DATA-002",
                "Synthetic baseline health check failed.",
                evidence={"issues": issues},
                recommended_actions=["Provide a complete synthetic baseline fixture."],
                owner="user",
            )
        )
    _print(
        {
            "status": "ok",
            "spec_version": SPEC_VERSION,
            "platform_version": __version__,
            "adapter": adapter,
            "capabilities": design.capabilities.model_dump(mode="json"),
            "features": {
                "design_id": design.design_id,
                "baseline_id": design.baseline.baseline_id,
                "scenarios": design.active_scenarios,
                "endpoint_count": len(design.endpoints),
                "shared_groups": sorted({endpoint.shared_group for endpoint in design.endpoints}),
                "synthetic": True,
            },
            "resources_validated": run_config is not None,
            "real_eda_jobs": 0,
            "synthetic": True,
        }
    )


@app.command()
def baseline(
    manifest: Path = typer.Option(..., exists=True, dir_okay=False, readable=True),
    contract: Path = typer.Option(..., exists=True, dir_okay=False, readable=True),
) -> None:
    """Validate baseline scenario coverage and report timing metrics."""

    design, qor_contract, _ = _load_inputs(manifest, contract, None)
    assert qor_contract is not None
    result = {}
    for scenario in design.active_scenarios:
        result[scenario] = {}
        for check in ("setup", "hold"):
            margin = getattr(qor_contract.hard_constraints, check).margin_ps
            metrics = TimingMetrics.from_slacks(
                [getattr(endpoint.scenario_slacks[scenario], check) for endpoint in design.endpoints],
                margin,
            )
            result[scenario][check] = metrics.model_dump(mode="json")
    _print(
        {
            "design_id": design.design_id,
            "baseline_id": design.baseline.baseline_id,
            "contract_id": qor_contract.contract_id,
            "contract_hash": qor_contract.content_hash,
            "timing": result,
            "synthetic": True,
        }
    )


@app.command()
def plan(
    manifest: Path = typer.Option(..., exists=True, dir_okay=False, readable=True),
    config: Path = typer.Option(Path("configs/default_run.yaml"), exists=True, dir_okay=False, readable=True),
    contract: Path = typer.Option(Path("configs/default_contract.yaml"), exists=True, dir_okay=False, readable=True),
    templates: Path = typer.Option(Path("configs/trial_templates.yaml"), exists=True, dir_okay=False, readable=True),
    template: str = typer.Option("default"),
    output: Path | None = typer.Option(None, dir_okay=False),
) -> None:
    """Generate a deterministic L1/L2 RepairPlan without modifying baseline data."""

    design, qor_contract, run_config = _load_inputs(manifest, contract, config)
    assert qor_contract is not None and run_config is not None
    _require_mock(run_config.run.adapter)
    action_templates = load_action_templates(templates)
    repair_plan = build_repair_plan(
        design, qor_contract, run_config, action_templates, template_name=template
    )
    destination = output or Path(run_config.run.output_dir) / repair_plan.run_id / "plans" / f"{repair_plan.plan_id}.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        json.dumps(repair_plan.model_dump(mode="json"), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    _print(
        {
            "status": "abstained" if repair_plan.abstained else "planned",
            "plan_id": repair_plan.plan_id,
            "run_id": repair_plan.run_id,
            "trial_id": repair_plan.trial_id,
            "plan_path": str(destination),
            "selected_actions": [action.action_type.value for action in repair_plan.actions],
            "l1_passed": repair_plan.combined_l1.passed if repair_plan.combined_l1 else None,
            "l2_passed": repair_plan.combined_l2.passed if repair_plan.combined_l2 else None,
            "abstain_reasons": repair_plan.abstain_reasons,
            "synthetic": True,
        }
    )


@app.command()
def portfolio(
    manifest: Path = typer.Option(..., exists=True, dir_okay=False, readable=True),
    config: Path = typer.Option(Path("configs/default_run.yaml"), exists=True, dir_okay=False, readable=True),
    contract: Path = typer.Option(Path("configs/default_contract.yaml"), exists=True, dir_okay=False, readable=True),
    templates: Path = typer.Option(Path("configs/trial_templates.yaml"), exists=True, dir_okay=False, readable=True),
) -> None:
    """Preview the default complementary portfolio without acquiring execution resources."""

    design, qor_contract, run_config = _load_inputs(manifest, contract, config)
    assert qor_contract is not None and run_config is not None
    _require_mock(run_config.run.adapter)
    action_templates = load_action_templates(templates)
    plans = [
        build_repair_plan(design, qor_contract, run_config, action_templates, template_name=name)
        for name in run_config.planner.initial_templates
    ]
    _print({
        "status": "planned",
        "run_id": plans[0].run_id if plans else None,
        "dynamic_supplement_enabled": run_config.planner.enable_dynamic_supplement,
        "max_trials": run_config.run.max_trials,
        "templates": [
            {
                "name": plan.config_source,
                "plan_id": plan.plan_id,
                "trial_id": plan.trial_id,
                "feasible": not plan.abstained,
                "abstain_reasons": plan.abstain_reasons,
                "local_soft_budget_violations": plan.combined_l2.soft_budget_violations if plan.combined_l2 else [],
            }
            for plan in plans
        ],
        "implementation_started": False,
        "contract_changed": False,
        "synthetic": True,
    })


@app.command()
def estimate(
    manifest: Path = typer.Option(..., exists=True, dir_okay=False, readable=True),
    config: Path = typer.Option(Path("configs/default_run.yaml"), exists=True, dir_okay=False, readable=True),
    contract: Path = typer.Option(Path("configs/default_contract.yaml"), exists=True, dir_okay=False, readable=True),
    template: list[str] | None = typer.Option(None),
    parallel: bool = typer.Option(False),
) -> None:
    """Validate a deterministic preflight estimate against every hard resource budget."""

    _, _, run_config = _load_inputs(manifest, contract, None)
    # Estimate uses the full RunConfig, while _load_inputs validates the design/contract pair.
    run_config = load_run_config(config)
    names = template or run_config.planner.initial_templates
    result = ResourceEstimator(run_config).validate_total(names, parallel=parallel)
    _print({
        "status": "ok",
        "estimate": result.model_dump(mode="json"),
        "implementation_started": False,
        "contract_changed": False,
        "synthetic": True,
    })


@app.command()
def explain(
    plan_file: Path | None = typer.Option(None, exists=True, dir_okay=False, readable=True),
    run: Path | None = typer.Option(None, file_okay=False),
    plan_id: str | None = typer.Option(None, "--plan"),
) -> None:
    """Explain root causes, selected actions, intervals, side effects, and alternatives."""

    if plan_file is None:
        if run is None or plan_id is None:
            raise ConfigError(
                diagnostic(
                    "PACT-CFG-006",
                    "explain requires --plan-file or both --run and --plan.",
                    recommended_actions=["Use the plan_path returned by the plan command."],
                    owner="user",
                )
            )
        plan_file = run / "plans" / f"{plan_id}.json"
    try:
        repair_plan = RepairPlan.model_validate_json(plan_file.read_text(encoding="utf-8"))
    except ValidationError as error:
        raise config_error(error, str(plan_file)) from error
    except OSError as error:
        raise ConfigError(
            diagnostic(
                "PACT-DATA-003",
                f"Cannot read RepairPlan: {error}",
                recommended_actions=["Check plan_path or regenerate the plan with the same seed."],
                owner="user",
            )
        ) from error
    _print(
        {
            "plan_id": repair_plan.plan_id,
            "abstained": repair_plan.abstained,
            "explanation": repair_plan.explanation.model_dump(mode="json"),
            "lookahead": repair_plan.lookahead.model_dump(mode="json"),
            "change_set_exported": repair_plan.change_set is not None,
            "synthetic": True,
        }
    )


def _print_run(result: RunExecution) -> None:
    _print(
        {
            "status": result.summary.status,
            "run_id": result.summary.run_id,
            "run_dir": str(result.run_dir),
            "backend": result.summary.execution_backend,
            "accepted_trial_id": result.summary.accepted_trial_id,
            "trials": result.summary.trial_ids,
            "rollback_count": result.summary.rollback_count,
            "planned_trial_count": result.summary.planned_trial_count,
            "dynamic_trials_consumed": result.summary.dynamic_trials_consumed,
            "skipped_trial_count": result.summary.skipped_trial_count,
            "active_lease_count": result.summary.active_lease_count,
            "stop_reason": result.summary.stop_reason,
            "saved_compute_cpu_hours": result.summary.saved_compute_cpu_hours,
            "eco_flow_count": result.summary.eco_flow_count,
            "rescue_flow_count": sum(execution.record.rescue_flows_used for execution in result.executions),
            "stopped_trial_ids": [
                execution.record.trial_id for execution in result.executions
                if execution.record.status.value == "STOPPED"
            ],
            "censored_trial_ids": [
                execution.record.trial_id for execution in result.executions if execution.record.censored
            ],
            "orphan_job_count": result.summary.orphan_job_count,
            "real_license_count": result.summary.real_license_count,
            "synthetic": True,
        }
    )


def _raise_no_clean(result: RunExecution) -> None:
    if result.summary.status == "NO_CLEAN_INCUMBENT":
        raise VerifierRejectedError(
            diagnostic(
                "PACT-VERIFY-001",
                "Run completed without a clean incumbent; baseline remains unchanged.",
                run_id=result.summary.run_id,
                evidence={"trial_ids": result.summary.trial_ids, "rollback_count": result.summary.rollback_count},
                impact={"incumbent": "none", "baseline": "unchanged"},
                recommended_actions=["Inspect verdicts and diagnostics before creating a new explicitly budgeted trial."],
                recovery_command=f"pact-eco diagnose --run {result.run_dir}",
                can_resume=False,
                owner="user",
            )
        )


@app.command()
def run(
    manifest: Path = typer.Option(..., exists=True, dir_okay=False, readable=True),
    contract: Path = typer.Option(Path("configs/default_contract.yaml"), exists=True, dir_okay=False, readable=True),
    config: Path = typer.Option(Path("configs/default_run.yaml"), exists=True, dir_okay=False, readable=True),
    templates: Path = typer.Option(Path("configs/trial_templates.yaml"), exists=True, dir_okay=False, readable=True),
    template: list[str] | None = typer.Option(None),
    parallel: bool = typer.Option(False),
    backend: str | None = typer.Option(None, help="local_mock or mock_isf"),
    stopping_mode: str | None = typer.Option(None, "--stopping-mode"),
) -> None:
    """Run a complete synthetic trial and verify final signoff independently."""

    design, qor_contract, run_config = _load_inputs(manifest, contract, config)
    assert qor_contract is not None and run_config is not None
    _require_mock(run_config.run.adapter)
    if backend or stopping_mode:
        raw = run_config.model_dump(mode="python")
        if backend:
            raw["run"]["execution_backend"] = backend
        if stopping_mode:
            raw["run"]["stopping_mode"] = stopping_mode
        try:
            run_config = RunConfig.model_validate(raw)
        except ValidationError as error:
            raise config_error(error, f"backend={backend}, stopping_mode={stopping_mode}") from error
    if run_config.run.execution_backend not in {"local_mock", "mock_isf"}:
        _require_mock("real_tool_required")
    result = MockRunEngine(
        design=design,
        contract=qor_contract,
        config=run_config,
        templates=load_action_templates(templates),
        truth=load_mock_truth(manifest),
    ).run(template, parallel=parallel)
    _print_run(result)
    _raise_no_clean(result)


def _load_run_context(run_dir: Path):
    try:
        design = DesignManifest.model_validate(
            yaml.safe_load((run_dir / "manifest.resolved.yaml").read_text(encoding="utf-8"))
        )
        qor_contract = load_contract(run_dir / "contract.resolved.yaml")
        run_config = load_run_config(run_dir / "config.resolved.yaml")
        truth_data = json.loads((run_dir / "private" / "mock_truth.json").read_text(encoding="utf-8"))
        truth = MockTruth.model_validate(truth_data["truth"])
        request_path = run_dir / "run_request.json"
        request = json.loads(request_path.read_text(encoding="utf-8")) if request_path.exists() else {}
    except (OSError, ValueError, KeyError) as error:
        raise ConfigError(
            diagnostic(
                "PACT-DATA-015",
                f"Run context is incomplete: {error}",
                recommended_actions=["Use the original run directory with resolved inputs and private Mock truth."],
                owner="user",
            )
        ) from error
    return design, qor_contract, run_config, truth, request


@app.command()
def verify(
    run_dir: Path = typer.Option(..., "--run", file_okay=False),
    trial: str = typer.Option(...),
) -> None:
    """Independently recompute a stored signoff verdict without changing trial state."""

    design, qor_contract, _, _, _ = _load_run_context(run_dir)
    trial_dir = run_dir / "trials" / trial
    try:
        record = TrialRecord.model_validate_json((trial_dir / "trial_record.json").read_text(encoding="utf-8"))
        signoff = SignoffResult.model_validate_json((trial_dir / "signoff.json").read_text(encoding="utf-8"))
    except OSError as error:
        raise ConfigError(
            diagnostic(
                "PACT-VERIFY-003",
                f"Stored trial/signoff cannot be loaded: {error}",
                run_id=record.run_id if 'record' in locals() else None,
                trial_id=trial,
                owner="user",
            )
        ) from error
    verdict = IndependentVerifier().verify(design, qor_contract, signoff, record.actual_actions)
    _print({"verdict": verdict.model_dump(mode="json"), "state_changed": False, "synthetic": True})
    if verdict.verdict == "REJECT":
        raise VerifierRejectedError(
            diagnostic(
                "PACT-VERIFY-002",
                "Independent re-verification rejected the stored signoff.",
                run_id=record.run_id,
                trial_id=trial,
                evidence={"reasons": verdict.reasons},
                impact={"baseline": "unchanged"},
                owner="user",
            )
        )


@app.command()
def rollback(
    run_dir: Path = typer.Option(..., "--run", file_okay=False),
    trial: str = typer.Option(...),
) -> None:
    """Mark a terminal non-incumbent trial rolled back without deleting evidence."""

    record_path = run_dir / "trials" / trial / "trial_record.json"
    try:
        record = TrialRecord.model_validate_json(record_path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ConfigError(
            diagnostic("PACT-DATA-016", f"Cannot load trial record: {error}", trial_id=trial, owner="user")
        ) from error
    incumbent = False
    incumbent_path = run_dir / "incumbent.json"
    if incumbent_path.exists():
        incumbent = json.loads(incumbent_path.read_text(encoding="utf-8"))["trial_id"] == trial
    if incumbent:
        raise StateTransitionError(
            diagnostic(
                "PACT-STATE-024",
                "The selected clean incumbent cannot be rolled back by the non-incumbent command.",
                run_id=record.run_id,
                trial_id=trial,
                impact={"incumbent": "unchanged", "baseline": "unchanged"},
                recommended_actions=["Select another verified incumbent before rollback."],
                owner="user",
            )
        )
    report = RollbackManager().rollback(record, "User-requested non-incumbent rollback", incumbent=False)
    record_path.write_text(
        json.dumps(record.model_dump(mode="json"), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    _print({"rollback": report.model_dump(mode="json"), "record_updated": True, "synthetic": True})


@app.command()
def recover(
    run_dir: Path = typer.Option(..., "--run", file_okay=False),
    mode: str = typer.Option("safe"),
) -> None:
    """Reconcile stale locks and preserve evidence in safe mode."""

    if mode != "safe":
        raise ConfigError(
            diagnostic(
                "PACT-CFG-007",
                "M2 supports only recover --mode safe.",
                recommended_actions=["Use --mode safe to disable dynamic/enforce behavior."],
                owner="user",
            )
        )
    try:
        journal = RunJournal.model_validate_json((run_dir / "journal.json").read_text(encoding="utf-8"))
    except OSError as error:
        raise ConfigError(
            diagnostic("PACT-STATE-025", f"Cannot load run journal: {error}", owner="user")
        ) from error
    from pact_eco.ops.recovery import RunLock

    lock = RunLock(run_dir, journal.run_id)
    if not lock.reconcile_stale():
        raise StateTransitionError(
            diagnostic(
                "PACT-STATE-023",
                "Run lock belongs to an active process or another run; recovery refused.",
                run_id=journal.run_id,
                owner="platform",
            )
        )
    report = JournalStore(run_dir).recover(journal)
    _print({"diagnostic": report.model_dump(mode="json"), "synthetic": True})


@app.command()
def resume(
    run_dir: Path = typer.Option(..., "--run", file_okay=False),
    templates: Path = typer.Option(Path("configs/trial_templates.yaml"), exists=True, dir_okay=False, readable=True),
) -> None:
    """Resume from verified checkpoints without repeating completed ECO apply."""

    design, qor_contract, run_config, truth, request = _load_run_context(run_dir)
    result = MockRunEngine(
        design=design,
        contract=qor_contract,
        config=run_config,
        templates=load_action_templates(templates),
        truth=truth,
        output_root=run_dir.parent,
    ).run(
        request.get("template_names", ["default"]),
        parallel=request.get("parallel", False),
        resume=True,
    )
    _print_run(result)
    _raise_no_clean(result)


@app.command()
def diagnose(run_dir: Path = typer.Option(..., "--run", file_okay=False)) -> None:
    """Return the latest stable diagnostic from events.jsonl."""

    try:
        events = read_jsonl(run_dir / "events.jsonl")
    except OSError as error:
        raise ConfigError(
            diagnostic("PACT-DATA-017", f"Cannot load run events: {error}", owner="user")
        ) from error
    diagnostics = [event["payload"] for event in events if event["event_type"] == "diagnostic"]
    _print({
        "status": "diagnostic_found" if diagnostics else "no_failure_diagnostic",
        "diagnostic": diagnostics[-1] if diagnostics else None,
        "event_count": len(events),
        "synthetic": True,
    })


def _make_orchestrator(backend: str):
    if backend in {"local", "local_mock"}:
        return LocalOrchestrator()
    if backend == "mock_isf":
        return MockISFAdapter()
    return ISFOrchestratorAdapter(backend=backend)


@orchestrator_app.command("doctor")
def orchestrator_doctor(backend: str = typer.Option("mock_isf", "--backend")) -> None:
    adapter = _make_orchestrator(backend)
    _print({"capabilities": adapter.discover_capabilities().model_dump(mode="json"), "synthetic": True})


@orchestrator_app.command("contract-test")
def orchestrator_contract_test(backend: str = typer.Option("mock_isf", "--backend")) -> None:
    adapter = _make_orchestrator(backend)
    request = FlowRequest(
        request_id="freq_contract",
        run_id="run_contract",
        trial_id="trial_contract",
        plan_id="plan_contract",
        idempotency_key="run_contract/trial_contract/attempt_00",
        baseline_ref="art_baseline",
        change_set_ref="art_change",
        contract_hash="d" * 64,
        stages=[
            FlowStageSpec(
                stage_id="apply",
                stage_type="ECO_APPLY",
                input_refs=["art_baseline", "art_change"],
                output_requirements=["execution_receipt"],
            ),
            FlowStageSpec(
                stage_id="legalize",
                stage_type="LEGALIZE",
                input_refs=["art_apply"],
                output_requirements=["checkpoint_qor"],
            ),
        ],
        checkpoint_map={"after_apply": "apply", "after_legalization": "legalize"},
        resource_policy_ref="resource_contract",
        callback_policy={"events": ["checkpoint_qor"], "allow_out_of_order": False},
        labels={"synthetic": True},
    )
    result = exercise_orchestrator_contract(adapter, request)
    _print({"status": "passed", "contract": result, "synthetic": True})


from pact_eco.cli_m5 import register_m5


register_m5(app)

from pact_eco.cli_m6 import register_m6


register_m6(app)

from pact_eco.cli_m7 import register_m7


register_m7(orchestrator_app)


def main() -> None:
    try:
        app()
    except PactError as error:
        typer.echo(
            json.dumps(error.diagnostic.model_dump(mode="json"), ensure_ascii=False, indent=2),
            err=True,
        )
        raise SystemExit(error.exit_code) from error


if __name__ == "__main__":
    main()
