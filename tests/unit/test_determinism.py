from __future__ import annotations

from pact_eco.utils.ids import stable_digest, stable_id
from pact_eco.utils.jsonl import read_jsonl, write_jsonl
from pact_eco.utils.seed import derive_seed, deterministic_random
from pact_eco.utils.weighted_stats import weighted_quantile


def test_stable_ids_and_seeds_are_repeatable():
    parts = ("run", 20261224, {"trial": "trial_001", "checkpoint": "after_route"})
    assert stable_id("act", *parts) == stable_id("act", *parts)
    assert stable_digest(*parts) == stable_digest(*parts)
    assert derive_seed(*parts) == derive_seed(*parts)
    assert derive_seed(*parts) != derive_seed("different", *parts)
    assert [deterministic_random(*parts).random() for _ in range(3)] == [
        deterministic_random(*parts).random() for _ in range(3)
    ]


def test_weighted_quantile_empty_small_and_weighted_samples():
    assert weighted_quantile([], 0.95) is None
    assert weighted_quantile([4.0], 0.95) == 4.0
    assert weighted_quantile([1.0, 2.0, 3.0], 0.0) == 1.0
    assert weighted_quantile([1.0, 2.0, 3.0], 0.5) == 2.0
    assert weighted_quantile([1.0, 100.0], 0.9, [9.0, 1.0]) == 1.0
    assert weighted_quantile([1.0, 100.0], 0.95, [0.0, 2.0]) == 100.0
    assert weighted_quantile([1.0], 0.5, [0.0]) is None


def test_jsonl_round_trip_is_sorted_and_utf8(tmp_path):
    path = tmp_path / "events.jsonl"
    records = [{"z": 1, "name": "合成"}, {"a": True, "z": 2}]
    write_jsonl(path, records)
    assert read_jsonl(path) == records
    assert path.read_text(encoding="utf-8").splitlines()[0].startswith('{"name"')
