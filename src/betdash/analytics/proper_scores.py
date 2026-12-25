"""Proper scoring rules and calibration diagnostics for probabilistic forecasts."""

from __future__ import annotations

from collections.abc import Iterable
from math import exp, log

Pair = tuple[float, int]

_EPS = 1e-15


def _clean(pairs: Iterable[Pair]) -> list[Pair]:
    cleaned: list[Pair] = []
    for prob, outcome in pairs:
        if outcome not in (0, 1):
            continue
        try:
            value = float(prob)
        except (TypeError, ValueError):
            continue
        if value != value:  # NaN
            continue
        cleaned.append((min(max(value, _EPS), 1.0 - _EPS), int(outcome)))
    return cleaned


def log_loss(pairs: Iterable[Pair]) -> float | None:
    data = _clean(pairs)
    if not data:
        return None
    return -sum(y * log(p) + (1 - y) * log(1 - p) for p, y in data) / len(data)


def brier_score(pairs: Iterable[Pair]) -> float | None:
    data = _clean(pairs)
    if not data:
        return None
    return sum((p - y) ** 2 for p, y in data) / len(data)


def roc_auc(pairs: Iterable[Pair]) -> float | None:
    """Rank-based AUC with tie handling (Mann-Whitney U)."""
    data = _clean(pairs)
    positives = sum(1 for _, y in data if y == 1)
    negatives = len(data) - positives
    if positives == 0 or negatives == 0:
        return None
    ordered = sorted(data, key=lambda item: item[0])
    rank_sum = 0.0
    index = 0
    while index < len(ordered):
        end = index
        while end + 1 < len(ordered) and ordered[end + 1][0] == ordered[index][0]:
            end += 1
        average_rank = (index + end) / 2.0 + 1.0
        for position in range(index, end + 1):
            if ordered[position][1] == 1:
                rank_sum += average_rank
        index = end + 1
    return (rank_sum - positives * (positives + 1) / 2.0) / (positives * negatives)


def brier_decomposition(pairs: Iterable[Pair], bins: int = 10) -> dict[str, float | None]:
    """Murphy decomposition: brier = reliability - resolution + uncertainty."""
    data = _clean(pairs)
    if not data:
        return {
            "reliability": None,
            "resolution": None,
            "uncertainty": None,
            "binned_brier": None,
        }
    base = sum(y for _, y in data) / len(data)
    reliability = 0.0
    resolution = 0.0
    for index in range(bins):
        low = index / bins
        high = (index + 1) / bins
        group = [
            (p, y) for p, y in data if p >= low and (p < high or (index == bins - 1 and p <= high))
        ]
        if not group:
            continue
        count = len(group)
        mean_prob = sum(p for p, _ in group) / count
        mean_outcome = sum(y for _, y in group) / count
        reliability += count * (mean_prob - mean_outcome) ** 2
        resolution += count * (mean_outcome - base) ** 2
    total = len(data)
    return {
        "reliability": reliability / total,
        "resolution": resolution / total,
        "uncertainty": base * (1.0 - base),
        "binned_brier": (reliability - resolution) / total + base * (1.0 - base),
    }


def calibration_slope_intercept(pairs: Iterable[Pair]) -> dict[str, float | None]:
    """Logistic recalibration y ~ intercept + slope * logit(p) via Newton-Raphson."""
    data = _clean(pairs)
    if len(data) < 10:
        return {"slope": None, "intercept": None}
    outcomes = [float(y) for _, y in data]
    if all(y == outcomes[0] for y in outcomes):
        return {"slope": None, "intercept": None}
    xs = [log(p / (1.0 - p)) for p, _ in data]
    intercept, slope = 0.0, 1.0
    for _ in range(100):
        grad_i = grad_s = 0.0
        h_ii = h_is = h_ss = 0.0
        for x, y in zip(xs, outcomes, strict=True):
            z = intercept + slope * x
            q = 1.0 / (1.0 + exp(-z)) if z >= 0 else exp(z) / (1.0 + exp(z))
            weight = q * (1.0 - q)
            residual = y - q
            grad_i += residual
            grad_s += residual * x
            h_ii += weight
            h_is += weight * x
            h_ss += weight * x * x
        determinant = h_ii * h_ss - h_is * h_is
        if abs(determinant) < 1e-12:
            break
        delta_i = (h_ss * grad_i - h_is * grad_s) / determinant
        delta_s = (-h_is * grad_i + h_ii * grad_s) / determinant
        intercept += delta_i
        slope += delta_s
        if abs(delta_i) < 1e-10 and abs(delta_s) < 1e-10:
            break
    return {"slope": slope, "intercept": intercept}
