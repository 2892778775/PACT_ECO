"""Deterministic bounded M3 portfolio scheduling and incumbent-aware supplements."""

from __future__ import annotations

from pact_eco.models.config import RunConfig
from pact_eco.planner.templates import TEMPLATE_ORDER


class PortfolioScheduler:
    def __init__(
        self,
        config: RunConfig,
        template_names: list[str],
        *,
        parallel: bool,
        safe_mode: bool = False,
        default_portfolio: bool = False,
    ) -> None:
        self.config = config
        self.pending = list(dict.fromkeys(template_names))
        self.requested = set(self.pending)
        self.safe_mode = safe_mode
        self.dynamic_enabled = (
            config.planner.enable_dynamic_supplement
            and not safe_mode
            and default_portfolio
        )
        # Explicit template lists are fixed, user-budgeted portfolios; the default
        # portfolio may skip not-yet-started trials after a clean incumbent.
        self.stop_on_incumbent = default_portfolio
        self.parallel = parallel
        self.dynamic_started = 0
        self.skipped: list[str] = []
        self.stop_reason: str | None = None

    @property
    def slots(self) -> int:
        if not self.parallel:
            return 1
        return min(self.config.run.parallel_slots, self.config.resources.max_parallel_trials)

    def next_batch(self, *, has_incumbent: bool, consumed: int) -> list[str]:
        if consumed >= self.config.run.max_trials:
            self._skip_pending("max_trials reached")
            return []
        if has_incumbent and self.pending and self.stop_on_incumbent:
            self._skip_pending("clean incumbent makes additional trials low value")
            return []
        if not self.pending:
            if has_incumbent or not self.dynamic_enabled:
                return []
            remaining = self.config.run.max_trials - consumed
            count = min(self.config.planner.max_new_trials_per_round, remaining)
            supplements = [name for name in TEMPLATE_ORDER if name not in self._all_requested()]
            new_trials = supplements[:count]
            self.pending.extend(new_trials)
            self.requested.update(new_trials)
            self.dynamic_started += len(new_trials)
            self.dynamic_enabled = bool(supplements[count:])
        if not self.pending:
            return []
        # A fixed explicit portfolio shares one incumbent snapshot across serial/parallel
        # execution so M4 shadow and enforce decisions remain backend-independent.
        count = len(self.pending) if not self.stop_on_incumbent else self.slots
        count = min(count, self.config.run.max_trials - consumed)
        batch = self.pending[:count]
        del self.pending[:count]
        return batch

    def _all_requested(self) -> set[str]:
        return set(self.requested)

    def _skip_pending(self, reason: str) -> None:
        self.skipped.extend(self.pending)
        self.pending.clear()
        self.stop_reason = reason
