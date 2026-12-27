"""Deterministic, read-only residual, run, and orchestration trace replay."""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

from pydantic import Field, ValidationError

from pact_eco.artifacts.refs import ArtifactRef
from pact_eco.errors import ConfigError, diagnostic
from pact_eco.history.residuals import scenario_signature
from pact_eco.metrics.report import RunMetrics, build_run_metrics
from pact_eco.models.base import SchemaModel
from pact_eco.models.config import RunConfig
from pact_eco.models.contract import QoRContract
from pact_eco.models.manifest import DesignManifest
from pact_eco.models.orchestration import ExecutionReceipt
from pact_eco.models.qor import SignoffResult
from pact_eco.models.trial import RepairPlan, ResidualRecord, RunSummary, TrialRecord
from pact_eco.metrics.timing import action_residuals
from pact_eco.utils.ids import stable_digest
from pact_eco.utils.jsonl import read_jsonl
from pact_eco.utils.weighted_stats import weighted_quantile
from pact_eco.verifier.common import metric_definitions_hash, scenario_set_hash


class TraceReplayEvent(SchemaModel):
    event_id: str
    job_id: str
    stage_id: str
    sequence: int = Field(ge=0)
    timestamp: str
    checkpoint: str
    event_type: str
    payload: dict = Field(default_factory=dict)
    metric_definitions_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    artifact_refs: list[ArtifactRef] = Field(default_factory=list)
    event_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    synthetic: Literal[True] = True


class ReplayReport(SchemaModel):
    mode: Literal["history", "run", "trace"]
    metrics: dict
    runs: list[RunMetrics] = Field(default_factory=list)
    comparison: dict = Field(default_factory=dict)
    trace: dict = Field(default_factory=dict)
    input_hash: str
    read_only: Literal[True] = True
    baseline_modified: Literal[False] = False
    synthetic: Literal[True] = True


def _read_records(path: Path) -> list[dict]:
    try:
        return read_jsonl(path)
    except (OSError, ValueError) as error:
        raise ConfigError(diagnostic(
            "PACT-DATA-201", f"Cannot read replay input {path}: {error}",
            recommended_actions=["Provide a readable UTF-8 JSONL file with versioned synthetic records."],
            impact={"replay_started": False, "baseline": "unchanged"}, owner="user",
        )) from error


def _residual_metrics(records: list[ResidualRecord]) -> dict:
    values = [abs(record.residual_ps) for record in records]
    return {
        "run_count": 0,
        "closure_at_1": None,
        "overall_closure_at_1": None,
        "eligible_coverage": None,
        "abstain_rate": None,
        "trials_to_closure": None,
        "rollback_rate": None,
        "residual_wns_ps": None,
        "residual_tns_ps": None,
        "residual_nvp": None,
        "residual_mae_ps": sum(values) / len(values) if values else 0.0,
        "residual_p90_ps": weighted_quantile(values, 0.90) or 0.0,
        "residual_p95_ps": weighted_quantile(values, 0.95) or 0.0,
        "residual_sample_count": len(values),
        "interval_coverage": None,
        "false_termination_rate": None,
        "wrong_continue_cost_cpu_hours": None,
        "saved_compute_cpu_hours": None,
        "cpu_hours": None,
        "wall_minutes": None,
        "resource_estimate_error": None,
        "eco_flow_count": None,
    }


class ReplayService:
    def __init__(self, *, design: DesignManifest, contract: QoRContract, config: RunConfig) -> None:
        self.design = design
        self.contract = contract
        self.config = config

    def history(self, path: str | Path, *, ablation: str = "warm-start") -> ReplayReport:
        if ablation not in {"warm-start", "global-only", "current-only"}:
            raise ConfigError(diagnostic(
                "PACT-CFG-201", f"Unknown replay ablation {ablation}.",
                recommended_actions=["Use warm-start, global-only, or current-only."], owner="user",
            ))
        raw = _read_records(Path(path))
        try:
            records = [ResidualRecord.model_validate(item) for item in raw]
        except ValidationError as error:
            raise ConfigError(diagnostic(
                "PACT-DATA-202", f"Residual replay schema validation failed: {error}",
                recommended_actions=["Use complete ResidualRecord objects; legacy partial rows are not accepted."],
                impact={"baseline": "unchanged"}, owner="user",
            )) from error
        seen = set()
        for record in records:
            if record.residual_id in seen:
                raise ConfigError(diagnostic(
                    "PACT-DATA-203", f"Duplicate residual_id {record.residual_id} in replay input.",
                    impact={"baseline": "unchanged"}, owner="user",
                ))
            seen.add(record.residual_id)
            self._validate_residual(record)
        selected = self._ablate(records, ablation)
        comparison = {
            name: _residual_metrics(self._ablate(records, name))
            for name in ("warm-start", "global-only", "current-only")
        }
        return ReplayReport(
            mode="history",
            metrics=_residual_metrics(selected),
            comparison={"ablation": ablation, "variants": comparison},
            input_hash=stable_digest(raw),
        )

    def _ablate(self, records: list[ResidualRecord], mode: str) -> list[ResidualRecord]:
        if mode == "global-only":
            return [record for record in records if record.design_id == "global"]
        if mode == "current-only":
            return [record for record in records if record.design_id == self.design.design_id]
        return list(records)

    def _validate_residual(self, record: ResidualRecord) -> None:
        expected_metric = metric_definitions_hash(self.contract)
        expected_scenario = scenario_signature(self.design)
        compatible_tools = set(record.compatible_tool_versions).union({record.tool_version})
        reasons = []
        if record.metric_definitions_hash != expected_metric:
            reasons.append("metric_definitions_hash mismatch")
        if record.units != self.design.units:
            reasons.append("units mismatch")
        if record.scenario_signature != expected_scenario:
            reasons.append("scenario/SI/variation/PBA signature mismatch")
        if self.config.history.current_tool_version not in compatible_tools:
            reasons.append("tool version incompatible")
        if reasons:
            raise ConfigError(diagnostic(
                "PACT-DATA-204", "Residual replay rejected incompatible metric or tool semantics.",
                evidence={"residual_id": record.residual_id, "reasons": reasons},
                recommended_actions=["Regenerate a normalized synthetic trace with matching contract, units, scenarios, and tool version."],
                impact={"replay_completed": False, "baseline": "unchanged"}, owner="user",
            ))

    def runs(self, run_dirs: list[str | Path]) -> ReplayReport:
        if not run_dirs:
            raise ConfigError(diagnostic("PACT-CFG-202", "Run replay requires at least one --run.", owner="user"))
        metrics = []
        all_residuals = []
        for run_dir in run_dirs:
            summary, executions = self._load_run(Path(run_dir))
            run_metrics = build_run_metrics(summary, executions)
            metrics.append(run_metrics)
            for execution in executions:
                if execution.signoff is not None and execution.plan.combined_l2 is not None:
                    values = action_residuals(execution.plan.combined_l2, execution.signoff)
                    all_residuals.extend(
                        abs(value) for scenarios in values.values() for checks in scenarios.values()
                        for value in checks.values()
                    )
        aggregate = self._aggregate(metrics, all_residuals)
        comparison = {
            "fixed_n": [item.run_id for item in metrics if item.trials_to_closure is not None],
            "dynamic_portfolio_run_ids": [
                summary.run_id for run_dir in run_dirs
                for summary in [RunSummary.model_validate_json((Path(run_dir) / "summary.json").read_text(encoding="utf-8"))]
                if summary.dynamic_trials_consumed > 0
            ],
        }
        return ReplayReport(
            mode="run", metrics=aggregate, runs=metrics, comparison=comparison,
            input_hash=stable_digest([str(Path(path)) for path in run_dirs], [item.model_dump(mode="json") for item in metrics]),
        )

    def _load_run(self, run_dir: Path):
        try:
            summary = RunSummary.model_validate_json((run_dir / "summary.json").read_text(encoding="utf-8"))
            executions = []
            for trial_id in summary.trial_ids:
                trial_dir = run_dir / "trials" / trial_id
                record = TrialRecord.model_validate_json((trial_dir / "trial_record.json").read_text(encoding="utf-8"))
                plan = RepairPlan.model_validate_json((run_dir / "plans" / f"{record.plan_id}.json").read_text(encoding="utf-8"))
                signoff = SignoffResult.model_validate_json((trial_dir / "signoff.json").read_text(encoding="utf-8")) if record.signoff_ref else None
                receipt = ExecutionReceipt.model_validate_json((trial_dir / "execution_receipt.json").read_text(encoding="utf-8")) if (trial_dir / "execution_receipt.json").exists() else None
                if signoff is not None:
                    reasons = []
                    if signoff.metric_definitions_hash != metric_definitions_hash(self.contract):
                        reasons.append("metric_definitions_hash mismatch")
                    if signoff.scenario_set_hash != scenario_set_hash(self.design):
                        reasons.append("scenario set hash mismatch")
                    if record.contract_hash != self.contract.content_hash:
                        reasons.append("contract hash mismatch")
                    if reasons:
                        raise ConfigError(diagnostic(
                            "PACT-DATA-205", "Run replay rejected inconsistent signoff semantics.",
                            evidence={"run_id": summary.run_id, "trial_id": trial_id, "reasons": reasons},
                            impact={"baseline": "unchanged"}, owner="user",
                        ))
                executions.append(SimpleNamespace(plan=plan, record=record, signoff=signoff, receipt=receipt))
            return summary, executions
        except ConfigError:
            raise
        except (OSError, ValueError, ValidationError) as error:
            raise ConfigError(diagnostic(
                "PACT-DATA-206", f"Cannot replay run {run_dir}: {error}",
                recommended_actions=["Use a complete synthetic run directory; no partial state is modified."],
                impact={"baseline": "unchanged"}, owner="user",
            )) from error

    @staticmethod
    def _aggregate(metrics: list[RunMetrics], residuals: list[float]) -> dict:
        sample_count = sum(item.residual_sample_count for item in metrics)
        interval_count = sum(item.interval_sample_count for item in metrics)
        interval_hits = sum((item.interval_coverage or 0.0) * item.interval_sample_count for item in metrics)
        trials = [item.trials_to_closure for item in metrics if item.trials_to_closure is not None]
        aggregate = {
            "run_count": len(metrics),
            "closure_at_1": sum(item.closure_at_1 for item in metrics) / len(metrics),
            "overall_closure_at_1": sum(item.overall_closure_at_1 for item in metrics) / len(metrics),
            "eligible_coverage": sum(item.eligible_coverage for item in metrics) / len(metrics),
            "abstain_rate": sum(item.abstain_rate for item in metrics) / len(metrics),
            "trials_to_closure": sum(trials) / len(trials) if trials else None,
            "rollback_rate": sum(item.rollback_rate for item in metrics) / len(metrics),
            "residual_wns_ps": min(item.residual_wns_ps for item in metrics),
            "residual_tns_ps": sum(item.residual_tns_ps for item in metrics),
            "residual_nvp": sum(item.residual_nvp for item in metrics),
            "residual_mae_ps": sum(item.residual_mae_ps * item.residual_sample_count for item in metrics) / sample_count if sample_count else 0.0,
            "residual_p90_ps": weighted_quantile(residuals, 0.90) or 0.0,
            "residual_p95_ps": weighted_quantile(residuals, 0.95) or 0.0,
            "residual_sample_count": sample_count,
            "interval_coverage": interval_hits / interval_count if interval_count else None,
            "false_termination_rate": None,
            "wrong_continue_cost_cpu_hours": sum(item.wrong_continue_cost_cpu_hours for item in metrics),
            "saved_compute_cpu_hours": sum(item.saved_compute_cpu_hours for item in metrics),
            "cpu_hours": sum(item.cpu_hours for item in metrics),
            "wall_minutes": sum(item.wall_minutes for item in metrics),
            "resource_estimate_error": {
                key: sum(item.resource_estimate_error.get(key, 0.0) for item in metrics) / len(metrics)
                for key in ("cpu_hours", "wall_minutes", "disk_gb")
            },
            "eco_flow_count": sum(item.eco_flow_count for item in metrics),
            "orphan_job_count": sum(item.orphan_job_count for item in metrics),
            "real_license_count": sum(item.real_license_count for item in metrics),
        }
        return aggregate

    def trace(self, path: str | Path) -> ReplayReport:
        source = Path(path)
        raw = _read_records(source)
        try:
            events = [TraceReplayEvent.model_validate(item) for item in raw]
        except ValidationError as error:
            raise ConfigError(diagnostic(
                "PACT-DATA-207", f"Orchestration trace schema validation failed: {error}",
                recommended_actions=["Use versioned TraceReplayEvent rows with metric and event hashes."],
                impact={"jobs_submitted": 0, "baseline": "unchanged"}, owner="user",
            )) from error
        by_job = {}
        for event in events:
            expected = stable_digest(event.model_dump(mode="json", exclude={"event_hash"}))
            if event.event_hash != expected:
                raise ConfigError(diagnostic(
                    "PACT-DATA-208", "Trace event hash mismatch; replay refused.",
                    evidence={"event_id": event.event_id}, impact={"jobs_submitted": 0}, owner="user",
                ))
            if event.metric_definitions_hash != metric_definitions_hash(self.contract):
                raise ConfigError(diagnostic(
                    "PACT-DATA-209", "Trace metric definitions do not match the active QoRContract.",
                    evidence={"event_id": event.event_id},
                    recommended_actions=["Normalize metric definitions before replay; do not mix contract versions."],
                    impact={"jobs_submitted": 0}, owner="user",
                ))
            for artifact in event.artifact_refs:
                self._verify_artifact(artifact, source.parent, event.event_id)
            by_job.setdefault(event.job_id, []).append(event)
        for job_id, job_events in by_job.items():
            ordered = sorted(job_events, key=lambda item: item.sequence)
            if [item.sequence for item in ordered] != list(range(len(ordered))):
                raise ConfigError(diagnostic(
                    "PACT-DATA-210", "Trace sequence is duplicated, missing, or out of order.",
                    evidence={"job_id": job_id},
                    recommended_actions=["Provide one contiguous sequence per job; ambiguous traces are not reordered implicitly."],
                    impact={"jobs_submitted": 0}, owner="user",
                ))
            if len({item.event_id for item in ordered}) != len(ordered):
                raise ConfigError(diagnostic(
                    "PACT-DATA-211", "Duplicate trace event_id detected.", evidence={"job_id": job_id},
                    impact={"jobs_submitted": 0}, owner="user",
                ))
        metrics = _residual_metrics([])
        metrics.update({
            "trace_event_count": len(events),
            "trace_job_count": len(by_job),
            "artifact_count": sum(len(event.artifact_refs) for event in events),
            "jobs_submitted": 0,
        })
        return ReplayReport(
            mode="trace", metrics=metrics,
            trace={
                "event_count": len(events), "job_count": len(by_job),
                "checkpoints": [event.checkpoint for event in sorted(events, key=lambda item: (item.job_id, item.sequence))],
                "final_event_types": [max(items, key=lambda item: item.sequence).event_type for items in by_job.values()],
                "jobs_submitted": 0, "artifact_hashes_verified": True,
            },
            input_hash=stable_digest(raw),
        )

    @staticmethod
    def _verify_artifact(artifact: ArtifactRef, trace_dir: Path, event_id: str) -> None:
        locator = Path(artifact.locator)
        if locator.is_absolute() or ".." in locator.parts:
            raise ConfigError(diagnostic(
                "PACT-DATA-212", "Replay artifact locator must remain relative to the trace directory.",
                evidence={"event_id": event_id, "artifact_id": artifact.artifact_id}, owner="user",
            ))
        path = trace_dir / locator
        try:
            digest = hashlib.sha256()
            size = 0
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    size += len(block)
                    digest.update(block)
        except OSError as error:
            raise ConfigError(diagnostic(
                "PACT-DATA-213", f"Cannot read replay artifact {artifact.artifact_id}: {error}",
                evidence={"event_id": event_id}, impact={"jobs_submitted": 0}, owner="user",
            )) from error
        if size != artifact.size_bytes or digest.hexdigest() != artifact.hash:
            raise ConfigError(diagnostic(
                "PACT-DATA-214", "Replay artifact size or SHA-256 hash mismatch.",
                evidence={
                    "event_id": event_id, "artifact_id": artifact.artifact_id,
                    "expected_size": artifact.size_bytes, "actual_size": size,
                    "expected_hash": artifact.hash, "actual_hash": digest.hexdigest(),
                },
                recommended_actions=["Restore the matching immutable artifact or regenerate the synthetic trace."],
                impact={"jobs_submitted": 0, "baseline": "unchanged"}, owner="user",
            ))
