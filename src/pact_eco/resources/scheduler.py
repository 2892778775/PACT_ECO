"""Shared M3 resource scheduler tying budgets, leases, slots, and disk checks."""

from __future__ import annotations

from pathlib import Path
import threading

from pact_eco.errors import ResourceError
from pact_eco.models.config import RunConfig
from pact_eco.resources.estimator import ResourceEstimator
from pact_eco.resources.leases import ResourceLease, ResourceLeaseManager
from pact_eco.resources.retention import DiskRetentionManager


class ResourceScheduler:
    def __init__(self, run_id: str, run_dir: str | Path, config: RunConfig, *, parallel: bool) -> None:
        self.run_id = run_id
        self.config = config
        self.parallel = parallel
        slots = config.run.parallel_slots if parallel else 1
        self.leases = ResourceLeaseManager(run_id, config.resources, parallel_slots=slots)
        self.disk = DiskRetentionManager(run_dir, config.resources)
        self.estimator = ResourceEstimator(config)
        self.degradation_count = 0
        self.actual_usage: dict[str, dict[str, float]] = {}
        self._usage_lock = threading.RLock()

    def reserve_shared(self) -> list[ResourceLease]:
        if self.config.resources.profile == "plan_only":
            return []
        try:
            license_lease = self.leases.acquire("run_shared", "implementation_license", "mock", 1)
            machine_lease = self.leases.acquire("run_shared", "machine", "mock_machine", 1)
            return [license_lease, machine_lease]
        except Exception:
            self.leases.release_all()
            raise

    def reserve_trial(self, trial_id: str) -> ResourceLease:
        return self.leases.acquire(trial_id, "parallel_slot", "local_slot", 1)

    def bind_job(self, lease_id: str, job_id: str) -> None:
        self.leases.bind_job(lease_id, job_id)

    def heartbeat(self, lease_id: str) -> None:
        self.leases.heartbeat(lease_id)

    def release_trial(self, trial_id: str) -> None:
        self.leases.release_trial(trial_id)

    def release_all(self) -> None:
        self.leases.release_all()

    def record_stage(self, trial_id: str) -> None:
        with self._usage_lock:
            usage = self.actual_usage.setdefault(trial_id, {"cpu_hours": 0.0, "wall_minutes": 0.0})
            usage["cpu_hours"] += ResourceEstimator.CPU_HOURS_PER_TRIAL / 5.0
            usage["wall_minutes"] += ResourceEstimator.WALL_MINUTES_PER_TRIAL / 5.0

    def check_rescue_budget(
        self,
        trial_id: str,
        *,
        cpu_hours: float | None = None,
        wall_minutes: float | None = None,
        disk_gb: float | None = None,
    ) -> dict[str, object]:
        rescue = self.config.rescue
        requested_cpu = rescue.max_cpu_hours if cpu_hours is None else cpu_hours
        requested_wall = rescue.max_wall_minutes if wall_minutes is None else wall_minutes
        requested_disk = rescue.max_disk_gb if disk_gb is None else disk_gb
        for name, value in (
            ("cpu", rescue.max_cpu_hours),
            ("wall_time", rescue.max_wall_minutes),
            ("disk", rescue.max_disk_gb),
        ):
            if value <= 0.0:
                return {"allowed": False, "reason": f"zero_{name}_rescue_budget"}
        if (
            requested_cpu > rescue.max_cpu_hours
            or requested_wall > rescue.max_wall_minutes
            or requested_disk > rescue.max_disk_gb
        ):
            return {"allowed": False, "reason": "rescue_cost_exceeds_reserved_budget"}
        with self._usage_lock:
            projected_cpu = sum(usage["cpu_hours"] for usage in self.actual_usage.values()) + requested_cpu
            trial_wall = self.actual_usage.get(trial_id, {}).get("wall_minutes", 0.0) + requested_wall
        if projected_cpu > self.config.resources.max_total_cpu_hours:
            return {"allowed": False, "reason": "run_cpu_hard_budget", "projected_cpu_hours": projected_cpu}
        if trial_wall > self.config.resources.max_wall_minutes:
            return {"allowed": False, "reason": "trial_wall_hard_budget", "projected_wall_minutes": trial_wall}
        try:
            self.disk.ensure_capacity(int(requested_disk * (1024 ** 3)))
        except ResourceError as error:
            return {"allowed": False, "reason": error.diagnostic.error_code}
        return {
            "allowed": True,
            "reason": "within_same_trial_budget",
            "cpu_hours": requested_cpu,
            "wall_minutes": requested_wall,
            "disk_gb": requested_disk,
            "lease_reused": True,
        }

    def record_rescue(self, trial_id: str, usage: dict[str, float]) -> None:
        with self._usage_lock:
            actual = self.actual_usage.setdefault(trial_id, {"cpu_hours": 0.0, "wall_minutes": 0.0})
            actual["cpu_hours"] += usage.get("rescue_cpu_hours", 0.0)
            actual["wall_minutes"] += usage.get("rescue_wall_minutes", 0.0)
            actual.update(usage)

    def heartbeat_for_trial(self, trial_id: str) -> None:
        for lease in list(self.leases.leases.values()):
            if lease.trial_id in {trial_id, "run_shared"} and lease.state == "active":
                self.heartbeat(lease.lease_id)

    def check_new_batch(self, requested_names: list[str], completed_names: list[str], *, additional_trials: int) -> None:
        # Validate the total projected budget, not merely the next small batch.
        self.estimator.validate_total(list(completed_names) + list(requested_names), parallel=self.parallel)
        self.disk.ensure_capacity(additional_trials * int(ResourceEstimator.DISK_GB_PER_TRIAL * (1024 ** 3)))
