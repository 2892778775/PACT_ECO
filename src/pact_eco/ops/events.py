"""Deterministic JSONL event logger for reproducible Mock runs."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from pact_eco.models.events import RunEvent
from pact_eco.utils.ids import stable_id
from pact_eco.utils.jsonl import read_jsonl, write_jsonl


class EventLogger:
    def __init__(self, run_id: str, path: str | Path) -> None:
        self.run_id = run_id
        self.path = Path(path)
        self.events: list[RunEvent] = []

    def load(self) -> None:
        if self.path.exists():
            self.events = [RunEvent.model_validate(event) for event in read_jsonl(self.path)]

    def emit(self, event_type: str, payload: dict | None = None, *, trial_id: str | None = None) -> RunEvent:
        sequence = len(self.events)
        event = RunEvent(
            event_id=stable_id("evt", self.run_id, sequence, event_type, trial_id),
            run_id=self.run_id,
            trial_id=trial_id,
            sequence=sequence,
            timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=sequence),
            event_type=event_type,
            payload=payload or {},
            synthetic=True,
        )
        self.events.append(event)
        return event

    def extend(self, events: list[tuple[str, dict, str | None]]) -> None:
        for event_type, payload, trial_id in events:
            self.emit(event_type, payload, trial_id=trial_id)

    def save(self) -> None:
        write_jsonl(self.path, [event.model_dump(mode="json") for event in self.events])
