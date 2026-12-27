"""Deterministic M3 resource lease lifecycle with heartbeat and reconciliation."""

from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from typing import Literal

from pydantic import model_validator

from pact_eco.errors import ResourceError, diagnostic
from pact_eco.models.base import SchemaModel
from pact_eco.models.config import ResourcePolicy
from pact_eco.utils.ids import stable_id


class ResourceLease(SchemaModel):
    lease_id: str
    run_id: str
    trial_id: str
    resource_type: str
    resource_name: str
    tokens: int
    job_id: str | None = None
    state: Literal["reserved", "active", "releasing", "released", "expired"]
    acquired_at: datetime
    heartbeat_at: datetime
    expires_at: datetime

    @model_validator(mode="after")
    def validate_time(self) -> "ResourceLease":
        if self.tokens < 0:
            raise ValueError("lease tokens cannot be negative")
        if self.expires_at <= self.acquired_at:
            raise ValueError("lease expires_at must be after acquired_at")
        if self.heartbeat_at < self.acquired_at:
            raise ValueError("lease heartbeat cannot predate acquisition")
        return self


class ResourceLeaseManager:
    def __init__(self, run_id: str, policy: ResourcePolicy, *, parallel_slots: int) -> None:
        self.run_id = run_id
        self.policy = policy
        self.parallel_slots = parallel_slots
        self.leases: dict[str, ResourceLease] = {}
        self.history: list[ResourceLease] = []
        self._lock = threading.RLock()

    def acquire(
        self,
        trial_id: str,
        resource_type: str,
        resource_name: str,
        tokens: int,
        *,
        job_id: str | None = None,
    ) -> ResourceLease:
        with self._lock:
            limit = self._limit(resource_type, resource_name)
            used = sum(
                lease.tokens for lease in self.leases.values()
                if lease.resource_type == resource_type
                and lease.resource_name == resource_name
                and lease.state in {"reserved", "active", "releasing"}
            )
            if tokens > 0 and used + tokens > limit:
                raise ResourceError(
                    diagnostic(
                        "PACT-RESOURCE-002",
                        f"Resource {resource_name} has no permitted lease capacity.",
                        run_id=self.run_id,
                        trial_id=trial_id,
                        evidence={"resource_type": resource_type, "requested_tokens": tokens, "used_tokens": used, "limit": limit},
                        recommended_actions=[
                            "Wait for explicit capacity or reduce parallel_slots.",
                            "Use plan-only before implementation if the configured exhaustion policy permits it.",
                        ],
                        impact={"lease_acquired": False, "remote_apply": "not_started"},
                        owner="user",
                    )
                )
            acquired = datetime(2026, 1, 1, tzinfo=timezone.utc)
            lease = ResourceLease(
                lease_id=stable_id("lease", self.run_id, trial_id, resource_type, resource_name),
                run_id=self.run_id,
                trial_id=trial_id,
                resource_type=resource_type,
                resource_name=resource_name,
                tokens=tokens,
                job_id=job_id,
                state="reserved",
                acquired_at=acquired,
                heartbeat_at=acquired,
                expires_at=acquired + timedelta(minutes=self.policy.max_wall_minutes),
            )
            if lease.lease_id in self.leases and self.leases[lease.lease_id].state != "released":
                raise ResourceError(
                    diagnostic(
                        "PACT-RESOURCE-007",
                        "Duplicate active lease identity requires reconciliation.",
                        run_id=self.run_id,
                        trial_id=trial_id,
                        owner="platform",
                    )
                )
            self.leases[lease.lease_id] = lease
            self.history.append(lease.model_copy(deep=True))
            lease.state = "active"
            self.history.append(lease.model_copy(deep=True))
            return lease.model_copy(deep=True)

    def bind_job(self, lease_id: str, job_id: str) -> None:
        with self._lock:
            self.leases[lease_id].job_id = job_id
            self.history.append(self.leases[lease_id].model_copy(deep=True))

    def heartbeat(self, lease_id: str) -> None:
        with self._lock:
            lease = self.leases[lease_id]
            if lease.state != "active":
                return
            lease.heartbeat_at = lease.heartbeat_at + timedelta(seconds=1)
            lease.expires_at = lease.heartbeat_at + timedelta(minutes=self.policy.max_wall_minutes)
            self.history.append(lease.model_copy(deep=True))

    def release(self, lease_id: str) -> None:
        with self._lock:
            lease = self.leases.get(lease_id)
            if lease is None or lease.state == "released":
                return
            lease.state = "releasing"
            self.history.append(lease.model_copy(deep=True))
            lease.state = "released"
            self.history.append(lease.model_copy(deep=True))

    def release_trial(self, trial_id: str) -> None:
        with self._lock:
            for lease in list(self.leases.values()):
                if lease.trial_id == trial_id:
                    self.release(lease.lease_id)

    def release_all(self) -> None:
        with self._lock:
            for lease_id in list(self.leases):
                self.release(lease_id)

    def reconcile(self) -> dict[str, object]:
        with self._lock:
            active = sorted(
                lease.lease_id for lease in self.leases.values()
                if lease.state in {"reserved", "active", "releasing"}
            )
            return {
                "run_id": self.run_id,
                "active_lease_ids": active,
                "expired_lease_ids": sorted(lease.lease_id for lease in self.leases.values() if lease.state == "expired"),
                "reconciliation_required": bool(active),
            }

    @property
    def active_lease_count(self) -> int:
        return len(self.reconcile()["active_lease_ids"])

    @property
    def expired_lease_count(self) -> int:
        return len(self.reconcile()["expired_lease_ids"])

    def snapshot(self) -> list[dict]:
        with self._lock:
            return [
                lease.model_dump(mode="json")
                for lease in sorted(self.history, key=lambda item: item.lease_id)
            ]

    def _limit(self, resource_type: str, resource_name: str) -> int:
        if resource_type == "parallel_slot":
            return self.parallel_slots
        if resource_type == "machine":
            return self.policy.max_machine_count
        if resource_type == "implementation_job":
            return self.policy.max_implementation_jobs
        if resource_type == "signoff_job":
            return self.policy.max_signoff_jobs
        if resource_type == "extraction_job":
            return self.policy.max_extraction_jobs
        return self.policy.license_tokens.get(resource_name, 0)
