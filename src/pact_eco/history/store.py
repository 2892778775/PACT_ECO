"""JSONL/SQLite TrialStore with deterministic residual identity and persistence."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from pydantic import ValidationError

from pact_eco.errors import ConfigError, ResourceError, config_error, diagnostic
from pact_eco.models.config import RunConfig
from pact_eco.models.trial import ResidualRecord
from pact_eco.utils.jsonl import read_jsonl, write_jsonl


class TrialStore:
    def __init__(self, path: str | Path, *, max_size_gb: float) -> None:
        self.path = Path(path)
        self.max_size_bytes = int(max_size_gb * (1024 ** 3))

    def append(self, records: list[ResidualRecord]) -> int:
        raise NotImplementedError

    def load(self) -> list[ResidualRecord]:
        raise NotImplementedError

    def _validate_size(self, additional_bytes: int = 0) -> None:
        current = self.path.stat().st_size if self.path.exists() else 0
        if current + additional_bytes > self.max_size_bytes:
            raise ResourceError(
                diagnostic(
                    "PACT-RESOURCE-101",
                    "History database exceeds its configured hard size limit.",
                    evidence={"current_bytes": current, "additional_bytes": additional_bytes, "limit_bytes": self.max_size_bytes},
                    recommended_actions=["Use a new explicitly bounded store or retain fewer synthetic records."],
                    impact={"history_write": "refused", "global_model_changed": False},
                    owner="user",
                )
            )


class JsonlTrialStore(TrialStore):
    def append(self, records: list[ResidualRecord]) -> int:
        existing = {record.residual_id: record for record in self.load()}
        before = len(existing)
        for record in records:
            existing[record.residual_id] = record
        payload = [existing[key].model_dump(mode="json") for key in sorted(existing)]
        encoded_size = sum(len(json.dumps(item, default=str)) + 1 for item in payload)
        self._validate_size(encoded_size)
        write_jsonl(self.path, payload)
        return len(existing) - before

    def load(self) -> list[ResidualRecord]:
        if not self.path.exists():
            return []
        try:
            return sorted(
                (ResidualRecord.model_validate(item) for item in read_jsonl(self.path)),
                key=lambda item: item.residual_id,
            )
        except (OSError, ValueError, ValidationError) as error:
            raise ConfigError(
                diagnostic(
                    "PACT-DATA-102",
                    f"Cannot load residual history from {self.path}: {error}",
                    recommended_actions=["Preserve the invalid file for audit and use a separate valid synthetic store."],
                    owner="user",
                )
            ) from error


class SQLiteTrialStore(TrialStore):
    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path)
        connection.execute(
            "CREATE TABLE IF NOT EXISTS residuals (residual_id TEXT PRIMARY KEY, design_id TEXT NOT NULL, scenario_id TEXT NOT NULL, action_type TEXT NOT NULL, payload TEXT NOT NULL)"
        )
        return connection

    def append(self, records: list[ResidualRecord]) -> int:
        self._validate_size(sum(len(record.model_dump_json()) + 1 for record in records))
        with self._connect() as connection:
            before = connection.execute("SELECT COUNT(*) FROM residuals").fetchone()[0]
            for record in records:
                connection.execute(
                    "INSERT OR REPLACE INTO residuals(residual_id, design_id, scenario_id, action_type, payload) VALUES (?, ?, ?, ?, ?)",
                    (record.residual_id, record.design_id, record.scenario_id, record.action_type, record.model_dump_json()),
                )
            after = connection.execute("SELECT COUNT(*) FROM residuals").fetchone()[0]
        return after - before

    def load(self) -> list[ResidualRecord]:
        if not self.path.exists():
            return []
        try:
            with self._connect() as connection:
                rows = connection.execute("SELECT payload FROM residuals ORDER BY residual_id").fetchall()
            return [ResidualRecord.model_validate(json.loads(row[0])) for row in rows]
        except (sqlite3.Error, ValueError, ValidationError) as error:
            raise ConfigError(
                diagnostic(
                    "PACT-DATA-102",
                    f"Cannot load SQLite residual history from {self.path}: {error}",
                    owner="user",
                )
            ) from error


def open_trial_store(config: RunConfig) -> TrialStore:
    cls = JsonlTrialStore if config.history.backend == "jsonl" else SQLiteTrialStore
    return cls(config.history.store_path, max_size_gb=config.resources.history_db_max_gb)
