"""Local immutable PolicyPack registry with shadow/canary/promote/rollback."""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import Field

from pact_eco.errors import ConfigError, diagnostic
from pact_eco.models.base import SchemaModel
from pact_eco.models.policy import PolicyPack
from pact_eco.overrides.validator import validate_policy_pack
from pact_eco.utils.ids import stable_digest, stable_id
from pact_eco.utils.jsonl import read_jsonl


class PolicyTrialPin(SchemaModel):
    trial_id: str
    active_pack: str
    shadow_pack: str | None = None
    canary: bool = False
    created_at: datetime
    synthetic: Literal[True] = True


class PolicyCanaryResult(SchemaModel):
    trial_id: str
    pack: str
    closure_at_1: bool
    residual_mae_ps: float = Field(ge=0.0)
    metrics: dict = Field(default_factory=dict)
    recorded_at: datetime
    synthetic: Literal[True] = True


class PolicyRegistryState(SchemaModel):
    active_pack: str = "builtin-v1@1.0.0"
    candidate_pack: str | None = None
    candidate_mode: Literal["shadow", "canary"] | None = None
    canary_required: int = Field(default=0, ge=0)
    pins: dict[str, PolicyTrialPin] = Field(default_factory=dict)
    canary_results: dict[str, PolicyCanaryResult] = Field(default_factory=dict)
    previous_active_packs: list[str] = Field(default_factory=list)
    updated_at: datetime
    synthetic: Literal[True] = True


def _ref(pack: PolicyPack) -> str:
    return f"{pack.pack_id}@{pack.pack_version}"


def policy_checksum(pack: PolicyPack, source_dir: str | Path, *, allow_network: bool = False) -> str:
    content_hashes = _content_hashes(pack, Path(source_dir), allow_network=allow_network)
    return stable_digest({
        "pack": pack.model_dump(mode="json", exclude={"checksum"}),
        "content_sha256": content_hashes,
    })


def _content_hashes(pack: PolicyPack, source_dir: Path, *, allow_network: bool) -> dict[str, str]:
    import hashlib

    hashes = {}
    for kind, locator in sorted(pack.contents.items()):
        if "://" in locator:
            raise ConfigError(diagnostic(
                "PACT-CAP-201", "Network PolicyPack content is refused by default.",
                evidence={"pack_id": pack.pack_id, "locator": locator, "allow_network": allow_network},
                recommended_actions=["Download through an approved manual channel and use local immutable files."],
                impact={"network_requests": 0, "activated": False}, owner="user",
            ))
        relative = Path(locator)
        if relative.is_absolute() or ".." in relative.parts:
            raise ConfigError(diagnostic(
                "PACT-UPGRADE-201", "PolicyPack content paths must be local and relative.",
                evidence={"pack_id": pack.pack_id, "locator": locator}, owner="user",
            ))
        path = source_dir / relative
        try:
            hashes[kind] = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError as error:
            raise ConfigError(diagnostic(
                "PACT-UPGRADE-202", f"Cannot read PolicyPack content {locator}: {error}",
                evidence={"pack_id": pack.pack_id}, impact={"activated": False}, owner="user",
            )) from error
    return hashes


class PolicyPackManager:
    def __init__(
        self,
        root: str | Path,
        *,
        allow_network: bool = False,
        platform_version: str = "2.2.0",
        contract_schema: str = "2.0",
    ) -> None:
        self.root = Path(root)
        self.allow_network = allow_network
        self.platform_version = platform_version
        self.contract_schema = contract_schema
        self.state_path = self.root / "registry.json"
        self.audit_path = self.root / "audit.jsonl"

    def check(self, pack: PolicyPack, source_dir: str | Path, *, capabilities: set[str] | None = None) -> dict:
        validate_policy_pack(
            pack, platform_version=self.platform_version, available_capabilities=capabilities
        )
        if pack.compatibility.contract_schema.split("+")[0].split(".")[0] != self.contract_schema.split(".")[0]:
            raise ConfigError(diagnostic(
                "PACT-UPGRADE-203", "PolicyPack contract schema is incompatible with the active contract.",
                evidence={"pack_id": pack.pack_id, "required": pack.compatibility.contract_schema},
                impact={"activated": False}, owner="model_owner",
            ))
        hashes = _content_hashes(pack, Path(source_dir), allow_network=self.allow_network)
        expected = stable_digest({
            "pack": pack.model_dump(mode="json", exclude={"checksum"}), "content_sha256": hashes,
        })
        if pack.checksum != expected:
            raise ConfigError(diagnostic(
                "PACT-UPGRADE-204", "PolicyPack checksum does not match its schema and content files.",
                evidence={"pack_id": pack.pack_id, "expected_checksum": expected, "actual_checksum": pack.checksum},
                recommended_actions=["Regenerate the checksum after reviewed content changes; do not bypass validation."],
                impact={"activated": False, "network_requests": 0}, owner="model_owner",
            ))
        return {
            "valid": True, "pack": _ref(pack), "checksum": pack.checksum,
            "content_sha256": hashes, "network_requests": 0, "synthetic": True,
        }

    def activate(self, pack: PolicyPack, source_dir: str | Path, *, mode: str, capabilities: set[str] | None = None) -> dict:
        if mode not in {"shadow", "canary"}:
            raise ConfigError(diagnostic(
                "PACT-UPGRADE-205", "Initial PolicyPack activation must use shadow or canary mode.",
                recommended_actions=["Promote only through the explicit promote command after evaluation."],
                impact={"active_pack_changed": False}, owner="user",
            ))
        report = self.check(pack, source_dir, capabilities=capabilities)
        state = self._load_state()
        ref = _ref(pack)
        pack_dir = self.root / "packs" / pack.pack_id / pack.pack_version
        stored_pack_path = pack_dir / "policy.json"
        if stored_pack_path.exists():
            stored = PolicyPack.model_validate_json(stored_pack_path.read_text(encoding="utf-8"))
            if stored.checksum != pack.checksum:
                raise ConfigError(diagnostic(
                    "PACT-UPGRADE-206", "The same PolicyPack version was already registered with different content.",
                    evidence={"pack": ref}, impact={"active_pack_changed": False}, owner="model_owner",
                ))
        else:
            bundle = pack_dir / "bundle"
            bundle.mkdir(parents=True, exist_ok=True)
            for locator in pack.contents.values():
                source = Path(source_dir) / locator
                target = bundle / locator
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
            stored_pack_path.write_text(
                json.dumps(pack.model_dump(mode="json"), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8", newline="\n",
            )
        if state.candidate_pack is not None and state.candidate_pack != ref:
            raise ConfigError(diagnostic(
                "PACT-UPGRADE-207", "Another PolicyPack rollout is already active.",
                evidence={"existing_candidate": state.candidate_pack, "requested_candidate": ref},
                recommended_actions=["Promote or roll back the current rollout before starting another."],
                impact={"active_pack_changed": False}, owner="user",
            ))
        state.candidate_pack = ref
        state.candidate_mode = mode
        state.canary_required = pack.rollout.canary_trials if mode == "canary" else 0
        self._save_state(state)
        self._audit("activated", ref, {"mode": mode, "active_pack": state.active_pack})
        report.update({"mode": mode, "active_pack": state.active_pack, "candidate_pack": ref})
        return report

    def pin_for_trial(self, trial_id: str, *, now: datetime | None = None) -> PolicyTrialPin:
        state = self._load_state()
        if trial_id in state.pins:
            return state.pins[trial_id]
        active = state.active_pack
        shadow = None
        canary = False
        if state.candidate_pack and state.candidate_mode == "shadow":
            shadow = state.candidate_pack
        elif state.candidate_pack and state.candidate_mode == "canary":
            used = sum(pin.active_pack == state.candidate_pack and pin.canary for pin in state.pins.values())
            if used < state.canary_required:
                active = state.candidate_pack
                canary = True
        pin = PolicyTrialPin(
            trial_id=trial_id, active_pack=active, shadow_pack=shadow, canary=canary,
            created_at=now or datetime.now(timezone.utc),
        )
        state.pins[trial_id] = pin
        self._save_state(state)
        self._audit("trial_pinned", active, {"trial_id": trial_id, "shadow_pack": shadow, "canary": canary})
        return pin

    def record_canary(self, trial_id: str, metrics: dict, *, now: datetime | None = None) -> PolicyCanaryResult:
        state = self._load_state()
        pin = state.pins.get(trial_id)
        if pin is None or not pin.canary or pin.active_pack != state.candidate_pack:
            raise ConfigError(diagnostic(
                "PACT-UPGRADE-208", "Canary results require a trial pinned to the current candidate pack.",
                evidence={"trial_id": trial_id}, owner="user",
            ))
        result = PolicyCanaryResult(
            trial_id=trial_id, pack=pin.active_pack,
            closure_at_1=bool(metrics["closure_at_1"]),
            residual_mae_ps=float(metrics.get("residual_mae_ps", 0.0)), metrics=metrics,
            recorded_at=now or datetime.now(timezone.utc),
        )
        state.canary_results[trial_id] = result
        self._save_state(state)
        self._audit("canary_recorded", pin.active_pack, {"trial_id": trial_id})
        return result

    def promote(self, pack_id: str, *, after_canary: bool = False) -> dict:
        state = self._load_state()
        if state.candidate_pack is None or state.candidate_pack.split("@")[0] != pack_id:
            raise ConfigError(diagnostic(
                "PACT-UPGRADE-209", "No matching candidate PolicyPack is available for promotion.",
                evidence={"pack_id": pack.pack_id, "candidate_pack": state.candidate_pack}, owner="user",
            ))
        if state.candidate_mode == "canary":
            results = [item for item in state.canary_results.values() if item.pack == state.candidate_pack]
            if not after_canary or len(results) < state.canary_required:
                raise ConfigError(diagnostic(
                    "PACT-UPGRADE-210", "Canary promotion requires the configured number of recorded trial results.",
                    evidence={"required": state.canary_required, "recorded": len(results)},
                    recommended_actions=["Replay canary trials and record their Closure/residual metrics before promotion."],
                    impact={"active_pack_changed": False}, owner="user",
                ))
        previous = state.active_pack
        state.previous_active_packs.append(previous)
        state.active_pack = state.candidate_pack
        promoted = state.active_pack
        state.candidate_pack = None
        state.candidate_mode = None
        state.canary_required = 0
        self._save_state(state)
        self._audit("promoted", promoted, {"previous_pack": previous, "after_canary": after_canary})
        return {"active_pack": promoted, "previous_pack": previous, "existing_pins_changed": False, "synthetic": True}

    def rollback(self, to_version: str) -> dict:
        state = self._load_state()
        candidates = list(reversed(state.previous_active_packs))
        candidates.extend(self._registered_refs())
        if to_version == state.active_pack.split("@")[-1]:
            target = state.active_pack
        else:
            target = next((ref for ref in candidates if ref.split("@")[-1] == to_version), None)
        if target is None:
            raise ConfigError(diagnostic(
                "PACT-UPGRADE-211", "Requested rollback version is not present in the immutable registry.",
                evidence={"to_version": to_version, "available": sorted(set(candidates + [state.active_pack]))},
                impact={"active_pack_changed": False}, owner="user",
            ))
        previous = state.active_pack
        if target != previous:
            state.previous_active_packs.append(previous)
        state.active_pack = target
        state.candidate_pack = None
        state.candidate_mode = None
        state.canary_required = 0
        self._save_state(state)
        self._audit("rolled_back", target, {"previous_pack": previous, "existing_pins_changed": False})
        return {"active_pack": target, "previous_pack": previous, "existing_pins_changed": False, "synthetic": True}

    def status(self) -> dict:
        return self._load_state().model_dump(mode="json")

    def bind_config(self, config, trial_id: str):
        pin = self.pin_for_trial(trial_id)
        raw = config.model_dump(mode="python")
        raw["upgrades"]["active_policy_pack"] = pin.active_pack
        bound = type(config).model_validate(raw)
        versions = {"policy_pack": pin.active_pack}
        if pin.shadow_pack:
            versions["shadow_policy_pack"] = pin.shadow_pack
        return bound, versions

    def _registered_refs(self) -> list[str]:
        packs = self.root / "packs"
        if not packs.exists():
            return []
        return [
            f"{pack_id.name}@{version.name}"
            for pack_id in packs.iterdir() if pack_id.is_dir()
            for version in pack_id.iterdir() if version.is_dir() and (version / "policy.json").exists()
        ]

    def _load_state(self) -> PolicyRegistryState:
        if self.state_path.exists():
            return PolicyRegistryState.model_validate_json(self.state_path.read_text(encoding="utf-8"))
        return PolicyRegistryState(updated_at=datetime.now(timezone.utc))

    def _save_state(self, state: PolicyRegistryState) -> None:
        state.updated_at = datetime.now(timezone.utc)
        self.root.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(
            json.dumps(state.model_dump(mode="json"), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8", newline="\n",
        )

    def _audit(self, event: str, pack: str, details: dict) -> None:
        history = read_jsonl(self.audit_path) if self.audit_path.exists() else []
        record = {
            "schema_version": "2.2", "audit_id": stable_id("policy_audit", event, pack, len(history)),
            "event": event, "pack": pack, "details": details,
            "occurred_at": datetime.now(timezone.utc).isoformat(), "synthetic": True,
        }
        history.append(record)
        from pact_eco.utils.jsonl import write_jsonl
        write_jsonl(self.audit_path, history)
