"""M3 disk ceiling checks with non-destructive protected-object retention."""

from __future__ import annotations

from pathlib import Path

from pact_eco.errors import ResourceError, diagnostic
from pact_eco.models.config import ResourcePolicy
from pact_eco.resources.estimator import DEGRADATION_ORDER


class DiskRetentionManager:
    def __init__(self, run_dir: str | Path, policy: ResourcePolicy) -> None:
        self.run_dir = Path(run_dir)
        self.policy = policy
        self.protected = set(policy.preserve_on_cleanup).union({"contract", "versions", "checkpoints"})
        self.rejection_count = 0

    def usage_bytes(self) -> int:
        if not self.run_dir.exists():
            return 0
        return sum(path.stat().st_size for path in self.run_dir.rglob("*") if path.is_file())

    def ensure_capacity(self, additional_bytes: int) -> None:
        current = self.usage_bytes()
        limit = int(self.policy.max_run_disk_gb * (1024 ** 3))
        if current + additional_bytes <= limit:
            return
        self.rejection_count += 1
        raise ResourceError(
            diagnostic(
                "PACT-RESOURCE-005",
                "Disk hard limit reached; new trial artifacts were refused.",
                evidence={
                    "current_bytes": current,
                    "additional_bytes": additional_bytes,
                    "limit_bytes": limit,
                    "protected_objects": sorted(self.protected),
                    "degradation_order": DEGRADATION_ORDER,
                },
                recommended_actions=[
                    "Stop new trials and finish current work.",
                    "Reduce parallel_slots or switch to plan-only before implementation.",
                    "Free disk explicitly or approve a larger finite max_run_disk_gb; protected evidence will not be deleted.",
                ],
                impact={"new_trial_started": False, "baseline": "protected", "incumbent": "protected", "audit_logs": "protected"},
                can_resume=True,
                owner="user",
            )
        )
