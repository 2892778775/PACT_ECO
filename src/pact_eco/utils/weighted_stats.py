"""Small-sample weighted statistics without numerical dependencies."""

from __future__ import annotations

import math


def weighted_quantile(
    values: list[float], quantile: float, weights: list[float] | None = None
) -> float | None:
    """Return the weighted lower-step quantile; an empty sample returns None."""

    if not 0.0 <= quantile <= 1.0:
        raise ValueError("quantile must be in [0, 1]")
    if not values:
        return None
    if any(not math.isfinite(value) for value in values):
        raise ValueError("values must be finite")
    if weights is None:
        weights = [1.0] * len(values)
    if len(weights) != len(values):
        raise ValueError("values and weights must have the same length")
    if any(not math.isfinite(weight) or weight < 0 for weight in weights):
        raise ValueError("weights must be finite and non-negative")
    pairs = sorted((value, weight) for value, weight in zip(values, weights) if weight > 0)
    total = sum(weight for _, weight in pairs)
    if total <= 0:
        return None
    if quantile == 0.0:
        return pairs[0][0]
    threshold = quantile * total
    cumulative = 0.0
    for value, weight in pairs:
        cumulative += weight
        if cumulative >= threshold:
            return value
    return pairs[-1][0]
