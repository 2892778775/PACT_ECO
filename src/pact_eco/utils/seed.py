"""Deterministic seed derivation; Python's randomized hash() is never used."""

from __future__ import annotations

import random

from pact_eco.utils.ids import stable_digest


def derive_seed(*parts: object) -> int:
    return int(stable_digest(*parts), 16) % (2**64)


def deterministic_random(*parts: object) -> random.Random:
    return random.Random(derive_seed(*parts))
