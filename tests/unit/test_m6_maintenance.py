from __future__ import annotations

import hashlib
import json
import os
import zipfile
from datetime import datetime, timezone

from pact_eco.ops.maintenance import RetentionGC, SupportBundleManager


def test_g34_gc_dry_run_and_apply_protect_recovery_state(run_config, tmp_path):
    run_dir = tmp_path / "run_gc"
    scratch = run_dir / "scratch/old.tmp"
    protected = run_dir / "checkpoints/protected.tmp"
    scratch.parent.mkdir(parents=True)
    protected.parent.mkdir(parents=True)
    scratch.write_bytes(b"expired scratch")
    protected.write_bytes(b"required checkpoint")
    old_timestamp = datetime(2000, 1, 1, tzinfo=timezone.utc).timestamp()
    os.utime(scratch, (old_timestamp, old_timestamp))
    os.utime(protected, (old_timestamp, old_timestamp))
    policy = run_config.resources.model_copy(update={"retention_days": 7})
    gc = RetentionGC(run_dir, policy)

    preview = gc.run(now=datetime.now(timezone.utc))
    assert preview.dry_run is True
    assert preview.deleted_file_count == preview.reclaimed_bytes == 0
    assert scratch.exists() and protected.exists()
    reasons = {item.path: item.reason for item in preview.candidates}
    assert reasons["scratch/old.tmp"] == "expired_temporary_artifact"
    assert reasons["checkpoints/protected.tmp"] == "protected_recovery_or_evidence"

    applied = gc.run(apply=True, now=datetime.now(timezone.utc))
    assert applied.dry_run is False
    assert applied.deleted_file_count == 1
    assert applied.reclaimed_bytes == len(b"expired scratch")
    assert not scratch.exists()
    assert protected.read_bytes() == b"required checkpoint"


def test_g32_support_bundle_redacts_excludes_and_enforces_size_limit(tmp_path):
    run_dir = tmp_path / "run_support"
    run_dir.mkdir()
    summary = {"run_id": "run_support", "synthetic": True, "status": "SUCCEEDED"}
    (run_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    sensitive_text = " ".join((
        "password" + "=correct-horse",
        "D:" + r"\Company\private\design",
        "https:" + "//internal.company.test/qor",
    ))
    (run_dir / "operator.log").write_text(sensitive_text, encoding="utf-8")
    (run_dir / "large.log").write_bytes(b"x" * 2048)
    (run_dir / "private").mkdir()
    (run_dir / "private/mock_truth.json").write_text('{"truth": "hidden"}', encoding="utf-8")
    (run_dir / "history.sqlite").write_bytes(b"raw database")
    before = {
        path.relative_to(run_dir).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in run_dir.rglob("*") if path.is_file()
    }

    output = tmp_path / "support.zip"
    result = SupportBundleManager(run_dir, max_size_mb=512 / (1024 * 1024)).create(output)
    assert result["synthetic"] is True
    assert result["private_included"] is False
    assert result["raw_database_included"] is False
    assert result["redaction_failure_count"] == 0
    assert result["redaction_count"] >= 3
    assert output.stat().st_size == result["archive_size_bytes"]
    with zipfile.ZipFile(output) as archive:
        names = set(archive.namelist())
        assert "summary.json" in names
        assert "operator.log" in names
        assert "private/mock_truth.json" not in names
        assert "history.sqlite" not in names
        assert "large.log" not in names
        assert "correct-horse" not in archive.read("operator.log").decode("utf-8")
        assert "D:\\Company" not in archive.read("operator.log").decode("utf-8")
        assert "internal.company" not in archive.read("operator.log").decode("utf-8")
        manifest = json.loads(archive.read("support_bundle_manifest.json"))
    assert manifest["run_id"] == "run_support"
    assert manifest["synthetic"] is True
    assert {item["path"] for item in manifest["skipped"]} >= {
        "large.log", "private/mock_truth.json", "history.sqlite"
    }
    assert any(item["reason"] == "size_limit" for item in manifest["skipped"])
    assert manifest["files"]
    after = {
        path.relative_to(run_dir).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in run_dir.rglob("*") if path.is_file()
    }
    assert after == before
