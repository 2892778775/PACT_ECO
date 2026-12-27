"""Allowlisted, sanitized, reproducible synthetic handoff package export."""

from __future__ import annotations

import ast
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import yaml

from pact_eco.errors import ConfigError, diagnostic
from pact_eco.models.manifest import HandoffManifest
from pact_eco.ops.security import (
    residual_sensitive_patterns, residual_source_patterns, sanitize_source_text, sanitize_text,
)
from pact_eco.utils.ids import stable_digest


class HandoffExporter:
    def __init__(self, source_root: str | Path) -> None:
        self.source_root = Path(source_root)

    def export(self, output_dir: str | Path) -> dict:
        output = Path(output_dir)
        if output.exists() and any(output.iterdir()):
            raise ConfigError(diagnostic(
                "PACT-DATA-217", "Handoff output must be a new or empty directory.",
                recommended_actions=["Choose a new directory; existing files are never overwritten implicitly."],
                impact={"handoff_created": False}, owner="user",
            ))
        output.mkdir(parents=True, exist_ok=True)
        sources = self._allowlisted_files()
        if not sources:
            raise ConfigError(diagnostic("PACT-DATA-218", "No handoff source files were found.", owner="user"))
        exported = []
        redaction_count = 0
        for source in sources:
            relative = source.relative_to(self.source_root)
            text = source.read_text(encoding="utf-8")
            if source.suffix == ".py":
                sanitized, count = sanitize_source_text(text)
                findings = residual_source_patterns(sanitized)
            else:
                sanitized, count = sanitize_text(text)
                findings = residual_sensitive_patterns(sanitized)
            if source.suffix == ".py":
                try:
                    ast.parse(sanitized, filename=relative.as_posix())
                except SyntaxError as error:
                    raise ConfigError(diagnostic(
                        "PACT-DATA-221", "Handoff redaction produced invalid Python source.",
                        evidence={"path": relative.as_posix(), "line": error.lineno, "detail": error.msg},
                        recommended_actions=["Construct synthetic credential fixtures at runtime and preserve valid Python syntax."],
                        impact={"handoff_created": False}, owner="platform",
                    )) from error
            if findings:
                raise ConfigError(diagnostic(
                    "PACT-DATA-219", "Sensitive data remained after handoff redaction.",
                    evidence={"path": relative.as_posix(), "findings": findings},
                    recommended_actions=["Remove company paths, credentials, internal URLs, and real design identifiers from the allowlisted source."],
                    impact={"handoff_created": False, "sensitive_data_included": True}, owner="user",
                ))
            target = output / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            # Preserve byte-exact immutable inputs when no redaction is needed.
            # In particular, universal-newline conversion must not change a
            # PolicyPack content hash during an otherwise read-only export.
            content = source.read_bytes() if count == 0 else sanitized.encode("utf-8")
            target.write_bytes(content)
            exported.append({
                "path": relative.as_posix(), "size_bytes": len(content),
                "sha256": hashlib.sha256(content).hexdigest(), "redaction_count": count,
            })
            redaction_count += count
        self._validate_fixtures(output)
        manifest = self._manifest(output, exported)
        manifest_path = output / "handoff/handoff_manifest.json"
        manifest_path.write_text(
            json.dumps(manifest.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        report = {
            "handoff_version": "1.0", "created_at": datetime.now(timezone.utc).isoformat(),
            "file_count": len(exported), "files": exported, "redaction_count": redaction_count,
            "redaction_failure_count": 0, "sensitive_data_included": False,
            "reproduction": {
                "install": "python -m pip install -e .[dev]",
                "tests": "python -m pytest",
                "mock_run": "pact-eco run --manifest fixtures/design_basic.yaml --config configs/default_run.yaml --contract configs/default_contract.yaml --templates configs/trial_templates.yaml",
                "contract_test": "pact-eco orchestrator contract-test --backend mock_isf",
            },
            "synthetic": True,
        }
        (output / "handoff/handoff_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        return {
            "output_dir": str(output), "file_count": len(exported) + 1,
            "code_hash": manifest.code_commit_or_hash,
            "dependency_lock_hash": manifest.dependency_lock_hash,
            "redaction_count": redaction_count, "redaction_failure_count": 0,
            "sensitive_data_included": False, "synthetic": True,
        }

    def _allowlisted_files(self) -> list[Path]:
        root = self.source_root
        files = [root / name for name in [
            "PACT-ECO_SPEC.md", "README.md", "M7_COMPANY_ONBOARDING.md", "pyproject.toml", ".gitignore",
        ]]
        for directory, patterns in {
            "src": ("*.py",), "tests": ("*.py",), "configs": ("*.yaml", "*.yml", "*.json"),
            "fixtures": ("*.yaml", "*.yml", "*.json", "*.jsonl"),
        }.items():
            base = root / directory
            if base.exists():
                for pattern in patterns:
                    files.extend(path for path in base.rglob(pattern) if "__pycache__" not in path.parts)
        files.append(root / "handoff/handoff_manifest.json")
        return sorted({path for path in files if path.is_file() and not path.is_symlink()}, key=lambda path: path.as_posix())

    @staticmethod
    def _validate_fixtures(output: Path) -> None:
        for path in (output / "fixtures").rglob("*"):
            if path.suffix not in {".yaml", ".yml", ".jsonl"}:
                continue
            if path.suffix == ".jsonl":
                rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
            else:
                rows = [yaml.safe_load(path.read_text(encoding="utf-8"))]
            if any(not isinstance(row, dict) or row.get("synthetic") is not True for row in rows):
                raise ConfigError(diagnostic(
                    "PACT-DATA-220", "Handoff fixtures must all have an explicit synthetic=true marker.",
                    evidence={"path": path.relative_to(output).as_posix()},
                    impact={"handoff_created": False, "sensitive_data_included": True}, owner="user",
                ))

    def _manifest(self, output: Path, exported: list[dict]) -> HandoffManifest:
        raw = json.loads((output / "handoff/handoff_manifest.json").read_text(encoding="utf-8"))
        raw["code_commit_or_hash"] = stable_digest([
            {"path": item["path"], "sha256": item["sha256"]} for item in exported
            if item["path"] != "handoff/handoff_manifest.json"
        ])
        raw["dependency_lock_hash"] = hashlib.sha256((output / "pyproject.toml").read_bytes()).hexdigest()
        raw["sensitive_data_included"] = False
        return HandoffManifest.model_validate(raw)
