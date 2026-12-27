"""M6 non-destructive GC preview and size-limited, redacted support bundles."""

from __future__ import annotations

import hashlib
import json
import os
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import yaml
from pydantic import Field

from pact_eco.errors import ConfigError, ResourceError, diagnostic
from pact_eco.models.base import SchemaModel
from pact_eco.models.config import ResourcePolicy
from pact_eco.ops.security import residual_sensitive_patterns, sanitize_data, sanitize_text


class BundleFileRecord(SchemaModel):
    path: str
    size_bytes: int = Field(ge=0)
    sha256: str
    redaction_count: int = Field(default=0, ge=0)


class SupportBundleManifest(SchemaModel):
    bundle_version: str = "1.0"
    run_id: str
    created_at: datetime
    files: list[BundleFileRecord] = Field(default_factory=list)
    skipped: list[dict] = Field(default_factory=list)
    max_size_bytes: int = Field(gt=0)
    uncompressed_size_bytes: int = Field(ge=0)
    archive_size_bytes: int = Field(default=0, ge=0)
    redaction_count: int = Field(default=0, ge=0)
    redaction_failure_count: int = Field(default=0, ge=0)
    private_included: bool = False
    raw_database_included: bool = False
    synthetic: bool = True


class GCItem(SchemaModel):
    path: str
    size_bytes: int = Field(ge=0)
    reason: str
    protected: bool = False
    references: list[str] = Field(default_factory=list)
    recovery_impact: str = "temporary object only"


class GCReport(SchemaModel):
    run_id: str
    dry_run: bool
    candidates: list[GCItem] = Field(default_factory=list)
    protected_objects: list[str] = Field(default_factory=list)
    reclaimed_bytes: int = Field(default=0, ge=0)
    deleted_file_count: int = Field(default=0, ge=0)
    synthetic: bool = True


class SupportBundleManager:
    def __init__(self, run_dir: str | Path, *, max_size_mb: float) -> None:
        self.run_dir = Path(run_dir)
        self.max_size_bytes = int(max_size_mb * 1024 * 1024)
        if self.max_size_bytes <= 0:
            raise ConfigError(diagnostic("PACT-CFG-204", "Support bundle size must be positive.", owner="user"))

    def create(self, output: str | Path) -> dict:
        summary = self._load_json(self.run_dir / "summary.json")
        if not summary.get("synthetic"):
            raise ConfigError(diagnostic(
                "PACT-DATA-215", "Only synthetic runs can be exported by the local support bundle workflow.",
                impact={"bundle_created": False}, owner="user",
            ))
        output = Path(output)
        temporary = output.with_suffix(output.suffix + ".tmp")
        temporary.parent.mkdir(parents=True, exist_ok=True)
        manifest = SupportBundleManifest(
            run_id=summary["run_id"], created_at=datetime.now(timezone.utc),
            max_size_bytes=self.max_size_bytes, uncompressed_size_bytes=0,
        )
        try:
            with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for path in sorted(self.run_dir.rglob("*")):
                    if not path.is_file() or path.is_symlink():
                        continue
                    relative = path.relative_to(self.run_dir).as_posix()
                    if self._excluded(relative):
                        manifest.skipped.append({"path": relative, "reason": "private_or_raw_database"})
                        continue
                    size = path.stat().st_size
                    if manifest.uncompressed_size_bytes + size > self.max_size_bytes:
                        manifest.skipped.append({"path": relative, "reason": "size_limit", "size_bytes": size})
                        continue
                    content, redactions = self._sanitize_file(path)
                    findings = residual_sensitive_patterns(content.decode("utf-8"))
                    if findings:
                        manifest.redaction_failure_count += 1
                        manifest.skipped.append({"path": relative, "reason": "redaction_failed", "findings": findings})
                        continue
                    if manifest.uncompressed_size_bytes + len(content) > self.max_size_bytes:
                        manifest.skipped.append({"path": relative, "reason": "size_limit_after_redaction", "size_bytes": len(content)})
                        continue
                    archive.writestr(relative, content)
                    manifest.files.append(BundleFileRecord(
                        path=relative, size_bytes=len(content), sha256=hashlib.sha256(content).hexdigest(),
                        redaction_count=redactions,
                    ))
                    manifest.redaction_count += redactions
                    manifest.uncompressed_size_bytes += len(content)
                manifest.archive_size_bytes = temporary.stat().st_size
                archive.writestr(
                    "support_bundle_manifest.json",
                    json.dumps(manifest.model_dump(mode="json"), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                )
            os.replace(temporary, output)
        except Exception:
            if temporary.exists():
                temporary.unlink()
            raise
        result = manifest.model_dump(mode="json")
        result.update({
            "bundle_path": str(output), "archive_size_bytes": output.stat().st_size,
            "archive_sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
        })
        return result

    def _sanitize_file(self, path: Path) -> tuple[bytes, int]:
        text = path.read_text(encoding="utf-8", errors="replace")
        suffix = path.suffix.lower()
        if suffix == ".json":
            data, count = sanitize_data(json.loads(text))
            return (json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"), count
        if suffix == ".jsonl":
            rows = []
            count = 0
            for line in text.splitlines():
                if not line.strip():
                    continue
                data, redactions = sanitize_data(json.loads(line))
                count += redactions
                rows.append(json.dumps(data, ensure_ascii=False, sort_keys=True))
            return ("\n".join(rows) + "\n").encode("utf-8"), count
        if suffix in {".yaml", ".yml"}:
            data, count = sanitize_data(yaml.safe_load(text))
            return yaml.safe_dump(data, sort_keys=True, allow_unicode=True).encode("utf-8"), count
        sanitized, count = sanitize_text(text)
        return sanitized.encode("utf-8"), count

    @staticmethod
    def _excluded(relative: str) -> bool:
        parts = Path(relative).parts
        suffix = Path(relative).suffix.lower()
        return (
            "private" in parts or "artifacts" in parts or "__pycache__" in parts
            or suffix in {".db", ".sqlite", ".sqlite3", ".pkl", ".npy", ".npz", ".tmp"}
        )

    @staticmethod
    def _load_json(path: Path) -> dict:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ConfigError(diagnostic(
                "PACT-DATA-216", f"Cannot load support bundle input {path}: {error}", owner="user",
            )) from error


class RetentionGC:
    """Default dry-run GC; only unprotected temporary run artifacts are eligible."""

    REQUIRED_PROTECTED = {
        "baseline", "incumbent", "verdict", "contract", "versions", "checkpoints", "audit_logs",
        "private", "artifacts", "events.jsonl", "journal.json", "summary.json", "trial_record.json",
        "signoff.json", "execution_receipt.json", "manifest.resolved.yaml", "contract.resolved.yaml",
        "config.resolved.yaml", "incumbent.json", "metrics.json", "leases.json",
    }

    def __init__(self, run_dir: str | Path, policy: ResourcePolicy) -> None:
        self.run_dir = Path(run_dir)
        self.policy = policy
        self.run_id = self.run_dir.name
        self.protected = self.REQUIRED_PROTECTED.union(policy.preserve_on_cleanup)

    def scan(self, *, now: datetime | None = None) -> GCReport:
        now = now or datetime.now(timezone.utc)
        incumbent_id = self._incumbent_id()
        report = GCReport(run_id=self.run_id, dry_run=True, protected_objects=sorted(self.protected))
        if not self.run_dir.exists():
            return report
        for path in sorted(self.run_dir.rglob("*")):
            if not path.is_file() or path.is_symlink() or not self._temporary(path):
                continue
            relative = path.relative_to(self.run_dir).as_posix()
            protected = self._protected(path, incumbent_id)
            age_days = (now.timestamp() - path.stat().st_mtime) / 86400.0
            expired = age_days >= self.policy.retention_days
            reason = "protected_recovery_or_evidence" if protected else (
                "expired_temporary_artifact" if expired else "temporary_artifact_within_retention"
            )
            report.candidates.append(GCItem(
                path=relative, size_bytes=path.stat().st_size, reason=reason, protected=protected,
                references=["incumbent"] if incumbent_id and incumbent_id in path.parts else [],
                recovery_impact="required for safe resume" if protected else "no final signoff or baseline impact",
            ))
        return report

    def run(self, *, apply: bool = False, now: datetime | None = None) -> GCReport:
        report = self.scan(now=now)
        report.dry_run = not apply
        if not apply:
            return report
        for item in report.candidates:
            if item.protected or item.reason != "expired_temporary_artifact":
                continue
            path = self.run_dir / item.path
            path.resolve().relative_to(self.run_dir.resolve())
            size = path.stat().st_size
            path.unlink()
            report.reclaimed_bytes += size
            report.deleted_file_count += 1
        return report

    def _temporary(self, path: Path) -> bool:
        parts = {part.lower() for part in path.parts}
        return (
            bool(parts.intersection({"tmp", "temp", "scratch"}))
            or path.suffix.lower() in {".tmp", ".route", ".extract"}
        )

    def _protected(self, path: Path, incumbent_id: str | None) -> bool:
        relative = path.relative_to(self.run_dir)
        if any(part in self.protected for part in relative.parts) or path.name in self.protected:
            return True
        if incumbent_id and len(relative.parts) >= 2 and relative.parts[0] == "trials" and relative.parts[1] == incumbent_id:
            return True
        return False

    def _incumbent_id(self) -> str | None:
        path = self.run_dir / "incumbent.json"
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))["trial_id"]
        except (OSError, ValueError, KeyError):
            return None
