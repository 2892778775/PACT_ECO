"""Crash-safe journal, idempotent recovery, and run-lock reconciliation."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Callable, Literal

from pydantic import Field

from pact_eco.errors import StateTransitionError, diagnostic
from pact_eco.models.base import SchemaModel
from pact_eco.models.events import DiagnosticReport


class RunJournal(SchemaModel):
    run_id: str
    config_hash: str
    status: Literal["RUNNING", "SUCCEEDED", "NO_CLEAN_INCUMBENT", "FAILED", "CRASHED", "RECOVERED"] = "RUNNING"
    completed_checkpoints: dict[str, list[str]] = Field(default_factory=dict)
    checkpoint_hashes: dict[str, dict[str, str]] = Field(default_factory=dict)
    active_jobs: dict[str, str] = Field(default_factory=dict)
    recovery_required: bool = False
    safe_mode: bool = False
    orphan_job_count: int = Field(default=0, ge=0)
    recovery_history: list[str] = Field(default_factory=list)


class JournalStore:
    def __init__(self, run_dir: str | Path) -> None:
        self.run_dir = Path(run_dir)
        self.path = self.run_dir / "journal.json"
        self._lock = threading.RLock()

    def load_or_create(self, run_id: str, config_hash: str) -> RunJournal:
        with self._lock:
            if self.path.exists():
                journal = RunJournal.model_validate_json(self.path.read_text(encoding="utf-8"))
                if journal.run_id != run_id or journal.config_hash != config_hash:
                    raise StateTransitionError(
                        diagnostic(
                            "PACT-STATE-018",
                            "Run journal identity/config hash mismatch; resume refused.",
                            evidence={"run_id": run_id},
                            recommended_actions=["Use the original run directory and resolved configuration."],
                            owner="platform",
                        )
                    )
                return journal
            journal = RunJournal(run_id=run_id, config_hash=config_hash)
            self.save(journal)
            return journal

    def save(self, journal: RunJournal) -> None:
        with self._lock:
            self.run_dir.mkdir(parents=True, exist_ok=True)
            payload = (json.dumps(journal.model_dump(mode="json"), ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
            temporary = self.path.with_suffix(".json.tmp")
            with temporary.open("wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)

    def record_checkpoint(self, journal: RunJournal, trial_id: str, checkpoint: str, event_hash: str) -> None:
        with self._lock:
            checkpoints = journal.completed_checkpoints.setdefault(trial_id, [])
            if checkpoint not in checkpoints:
                checkpoints.append(checkpoint)
            journal.checkpoint_hashes.setdefault(trial_id, {})[checkpoint] = event_hash
            self.save(journal)

    def set_active_job(self, journal: RunJournal, trial_id: str, job_id: str) -> None:
        with self._lock:
            journal.active_jobs[trial_id] = job_id
            self.save(journal)

    def clear_active_job(self, journal: RunJournal, trial_id: str) -> None:
        with self._lock:
            journal.active_jobs.pop(trial_id, None)
            self.save(journal)

    def mark(self, journal: RunJournal, status: str, *, recovery_required: bool = False) -> None:
        with self._lock:
            journal.status = status
            journal.recovery_required = recovery_required
            self.save(journal)

    def recover(
        self,
        journal: RunJournal,
        release_callback: Callable[[str, str], None] | None = None,
    ) -> DiagnosticReport:
        with self._lock:
            if journal.status == "RECOVERED" and not journal.active_jobs:
                return self._report(journal, True, "Run was already recovered; no action was repeated.")
            unresolved = dict(journal.active_jobs)
            if release_callback:
                for trial_id, job_id in sorted(unresolved.items()):
                    release_callback(trial_id, job_id)
                    journal.active_jobs.pop(trial_id, None)
                unresolved = dict(journal.active_jobs)
            if unresolved:
                journal.status = "CRASHED"
                journal.recovery_required = True
                journal.orphan_job_count = len(unresolved)
                self.save(journal)
                return self._report(journal, False, "Remote job release is unconfirmed; evidence preserved.")
            journal.orphan_job_count = 0
            journal.recovery_required = False
            journal.safe_mode = True
            journal.status = "RECOVERED"
            marker = f"recovered:{len(journal.recovery_history)}"
            if not journal.recovery_history or journal.recovery_history[-1] != marker:
                journal.recovery_history.append(marker)
            self.save(journal)
            return self._report(journal, True, "Safe recovery completed; no active local jobs remain.")

    def _report(self, journal: RunJournal, can_resume: bool, summary: str) -> DiagnosticReport:
        return DiagnosticReport(
            error_code="PACT-STATE-020" if can_resume else "PACT-STATE-021",
            summary=summary,
            run_id=journal.run_id,
            evidence={
                "status": journal.status,
                "active_jobs": dict(journal.active_jobs),
                "completed_checkpoints": dict(journal.completed_checkpoints),
                "safe_mode": journal.safe_mode,
            },
            impact={"baseline": "unchanged", "orphan_job_count": journal.orphan_job_count},
            recommended_actions=[
                "Resume only from a confirmed checkpoint; safe mode disables dynamic supplement and enforce stopping.",
                "Use the original config and checkpoint hashes when resuming.",
            ],
            recovery_command=f"pact-eco resume --run runs/{journal.run_id}",
            can_resume=can_resume,
            owner="platform",
        )


class RunLock:
    def __init__(self, run_dir: str | Path, run_id: str) -> None:
        self.run_dir = Path(run_dir)
        self.run_id = run_id
        self.path = self.run_dir / "run.lock"
        self.acquired = False

    def acquire(self) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"run_id": self.run_id, "pid": os.getpid()}, sort_keys=True)
        try:
            descriptor = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        except FileExistsError as error:
            raise StateTransitionError(
                diagnostic(
                    "PACT-STATE-017",
                    "Another run owns this lock or a previous lock needs reconciliation.",
                    run_id=self.run_id,
                    evidence={"lock_present": True},
                    recommended_actions=["Run safe recovery; never remove another run's active lock."],
                    recovery_command=f"pact-eco recover --run runs/{self.run_id} --mode safe",
                    owner="platform",
                )
            ) from error
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(payload)
        self.acquired = True

    def release(self) -> None:
        if self.acquired and self.path.exists():
            self.path.unlink()
        self.acquired = False

    def reconcile_stale(self) -> bool:
        if not self.path.exists():
            return True
        try:
            owner = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            owner = {}
        if owner.get("run_id") != self.run_id:
            return False
        pid = owner.get("pid")
        if isinstance(pid, int) and self._process_alive(pid):
            return False
        self.path.unlink()
        return True

    @staticmethod
    def _process_alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
            return True
        except (OSError, OverflowError, ValueError):
            return False
