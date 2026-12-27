"""Versioned EngineerOverride workflow with dry-run, revoke, audit, and calibration."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from pact_eco.errors import ConfigError, diagnostic
from pact_eco.models.history import DesignCalibration, OverrideAuditRecord
from pact_eco.models.policy import EngineerOverride
from pact_eco.models.trial import RepairPlan
from pact_eco.overrides.scope import effect_targets_action, scope_matches
from pact_eco.overrides.validator import validate_override_active
from pact_eco.utils.ids import stable_id
from pact_eco.utils.jsonl import read_jsonl, write_jsonl


class OverrideManager:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.overrides_path = self.root / "overrides.jsonl"
        self.audit_path = self.root / "audit.jsonl"
        self.calibrations_path = self.root / "calibrations.jsonl"

    def list_overrides(self) -> list[EngineerOverride]:
        if not self.overrides_path.exists():
            return []
        return [EngineerOverride.model_validate(item) for item in read_jsonl(self.overrides_path)]

    def validate(self, override: EngineerOverride, *, now: datetime | None = None) -> None:
        validate_override_active(override, now or datetime.now(timezone.utc))
        if override.approval.status != "approved":
            raise ConfigError(
                diagnostic(
                    "PACT-UPGRADE-101",
                    "EngineerOverride requires explicit approval before application.",
                    evidence={"override_id": override.override_id, "approval": override.approval.status},
                    owner="user",
                )
            )
        if override.effect.type not in {"residual_bias", "action_mask"}:
            raise ConfigError(
                diagnostic(
                    "PACT-UPGRADE-102",
                    "M5 applies only residual_bias and action_mask overrides to active planning.",
                    evidence={"override_id": override.override_id, "effect_type": override.effect.type},
                    recommended_actions=["Keep decision/model rollout controls in their applicable later milestone."],
                    owner="user",
                )
            )
        if override.effect.setup_optimism_bias_ps < 0.0:
            raise ConfigError(
                diagnostic(
                    "PACT-UPGRADE-103",
                    "Negative residual bias is refused because it could relax the signed QoR safety posture.",
                    evidence={"override_id": override.override_id},
                    recommended_actions=["Create a reviewed contract version if a different hard contract is truly required."],
                    impact={"contract_changed": False, "global_model_changed": False},
                    owner="user",
                )
            )

    def dry_run(
        self,
        override: EngineerOverride,
        *,
        plan: RepairPlan | None = None,
        design=None,
        now: datetime | None = None,
    ) -> dict:
        self.validate(override, now=now)
        actions = []
        if plan is not None and design is not None:
            actions = [
                action.action_id
                for action in plan.candidate_actions
                if effect_targets_action(override, action)
                and any(
                    scope_matches(
                        override.scope,
                        design_id=design.design_id,
                        project_family=design.project_family,
                        plan_id=plan.plan_id,
                        trial_id=plan.trial_id,
                        action=action,
                        scenario=scenario,
                    )
                    for scenario in design.active_scenarios
                )
            ]
        report = {
            "override_id": override.override_id,
            "dry_run": True,
            "applied": False,
            "affected_plan_ids": [plan.plan_id] if plan is not None else [],
            "affected_trial_ids": [plan.trial_id] if plan is not None else [],
            "affected_action_ids": actions,
            "requires_l2_recheck": override.application.mode == "new_candidates_and_recheck_active_plan",
            "use_count": override.use_count,
            "global_model_changed": False,
            "contract_changed": False,
            "synthetic": True,
        }
        self._audit(override, "dry_run", override.author, report, now=now)
        return report

    def apply(self, override: EngineerOverride, *, now: datetime | None = None) -> dict:
        self.validate(override, now=now)
        existing = {item.override_id: item for item in self.list_overrides()}
        previous = existing.get(override.override_id)
        if previous is not None:
            self.validate(previous, now=now)
        use_count = (previous.use_count if previous else override.use_count) + 1
        if use_count > override.application.max_uses:
            raise ConfigError(
                diagnostic(
                    "PACT-UPGRADE-104",
                    "EngineerOverride use_count would exceed max_uses.",
                    evidence={"override_id": override.override_id, "max_uses": override.application.max_uses},
                    owner="user",
                )
            )
        applied = override.model_copy(update={"use_count": use_count})
        existing[override.override_id] = applied
        self._save_overrides(existing)
        report = {
            "override_id": override.override_id,
            "dry_run": False,
            "applied": True,
            "use_count": use_count,
            "requires_l2_recheck": override.application.mode == "new_candidates_and_recheck_active_plan",
            "global_model_changed": False,
            "contract_changed": False,
            "synthetic": True,
        }
        self._audit(applied, "applied", override.author, report, now=now)
        return report

    def revoke(self, override_id: str, *, actor: str = "local_user", now: datetime | None = None) -> dict:
        existing = {item.override_id: item for item in self.list_overrides()}
        if override_id not in existing:
            raise ConfigError(
                diagnostic("PACT-UPGRADE-105", f"Unknown EngineerOverride {override_id}.", owner="user")
            )
        revoked = existing[override_id].model_copy(update={"revoked": True})
        existing[override_id] = revoked
        self._save_overrides(existing)
        report = {
            "override_id": override_id,
            "revoked": True,
            "requires_l2_recheck": True,
            "global_model_changed": False,
            "contract_changed": False,
            "synthetic": True,
        }
        self._audit(revoked, "revoked", actor, report, now=now)
        return report

    def commit_calibration(self, override_id: str, *, actor: str = "local_user", now: datetime | None = None) -> DesignCalibration:
        override = next((item for item in self.list_overrides() if item.override_id == override_id), None)
        if override is None or override.use_count <= 0:
            raise ConfigError(
                diagnostic(
                    "PACT-UPGRADE-106",
                    "Calibration requires an applied EngineerOverride with recorded usage evidence.",
                    evidence={"override_id": override_id},
                    owner="user",
                )
            )
        if override.effect.type != "residual_bias" or not override.scope.design_id:
            raise ConfigError(
                diagnostic(
                    "PACT-UPGRADE-107",
                    "Only design-scoped residual_bias corrections can become design-local calibration.",
                    evidence={"override_id": override_id, "scope": override.scope.type},
                    owner="user",
                )
            )
        calibration = DesignCalibration(
            calibration_id=stable_id("cal", override_id, override.scope.design_id),
            design_id=override.scope.design_id,
            source_override_id=override_id,
            action_types=list(override.effect.action_types),
            setup_optimism_bias_ps=override.effect.setup_optimism_bias_ps,
            additional_guardband_ps=override.effect.additional_guardband_ps,
            increase_uncertainty_pct=override.effect.increase_uncertainty_pct,
            created_at=now or datetime.now(timezone.utc),
            synthetic=True,
        )
        calibrations = []
        if self.calibrations_path.exists():
            calibrations = [DesignCalibration.model_validate(item) for item in read_jsonl(self.calibrations_path)]
        by_id = {item.calibration_id: item for item in calibrations}
        by_id[calibration.calibration_id] = calibration
        write_jsonl(self.calibrations_path, [by_id[key].model_dump(mode="json") for key in sorted(by_id)])
        self._audit(override, "calibration_committed", actor, {
            "calibration_id": calibration.calibration_id,
            "design_id": calibration.design_id,
            "global_model_changed": False,
        }, now=now)
        return calibration

    def _save_overrides(self, records: dict[str, EngineerOverride]) -> None:
        write_jsonl(self.overrides_path, [records[key].model_dump(mode="json") for key in sorted(records)])

    def _audit(self, override: EngineerOverride, event: str, actor: str, details: dict, *, now: datetime | None) -> None:
        history = read_jsonl(self.audit_path) if self.audit_path.exists() else []
        occurred = now or datetime.now(timezone.utc)
        record = OverrideAuditRecord(
            audit_id=stable_id("audit", override.override_id, event, len(history), override.use_count),
            override_id=override.override_id,
            event=event,
            actor=actor,
            occurred_at=occurred,
            details=details,
            synthetic=True,
        )
        history.append(record.model_dump(mode="json"))
        write_jsonl(self.audit_path, history)
