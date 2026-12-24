"""Small, dependency-free odds math helpers."""

from __future__ import annotations

from collections.abc import Sequence
from fractions import Fraction


def _require_decimal(odds: float) -> float:
    value = float(odds)
    if value <= 1.0:
        raise ValueError("decimal odds must be greater than 1.0")
    return value


def implied_probability(odds: float) -> float:
    """Convert decimal odds to raw implied probability."""
    return 1.0 / _require_decimal(odds)


def no_vig(odds: Sequence[float]) -> list[float]:
    """Normalize a set of decimal odds to probabilities summing to one."""
    if not odds:
        return []
    inverses = [implied_probability(value) for value in odds]
    total = sum(inverses)
    return [value / total for value in inverses]


def american_to_decimal(american: float) -> float:
    """Convert American odds to decimal odds."""
    value = float(american)
    if value == 0:
        raise ValueError("American odds cannot be zero")
    if value > 0:
        return 1.0 + value / 100.0
    return 1.0 + 100.0 / abs(value)


def decimal_to_american(odds: float) -> int:
    """Convert decimal odds to American odds rounded to the nearest integer."""
    decimal = _require_decimal(odds)
    if decimal >= 2.0:
        return int(round((decimal - 1.0) * 100.0))
    return int(round(-100.0 / (decimal - 1.0)))


def fractional_to_decimal(fraction: str | tuple[int, int]) -> float:
    """Convert fractional odds such as ``5/2`` to decimal odds."""
    if isinstance(fraction, tuple):
        numerator, denominator = fraction
    else:
        parts = str(fraction).strip().split("/")
        if len(parts) != 2:
            raise ValueError("fractional odds must look like '5/2'")
        try:
            numerator, denominator = int(parts[0]), int(parts[1])
        except ValueError as exc:
            raise ValueError("fractional odds must look like '5/2'") from exc
    if numerator <= 0 or denominator <= 0:
        raise ValueError("fractional odds must be positive")
    return 1.0 + numerator / denominator


def decimal_to_fractional(odds: float, max_denominator: int = 1000) -> str:
    """Convert decimal odds to a readable fractional form."""
    decimal = _require_decimal(odds)
    ratio = Fraction(decimal - 1.0).limit_denominator(max_denominator)
    return f"{ratio.numerator}/{ratio.denominator}"


def expected_value(odds: float, probability: float, stake: float = 1.0) -> float:
    """Expected profit of a bet at decimal odds."""
    if not 0.0 <= probability <= 1.0:
        raise ValueError("probability must be between 0 and 1")
    return stake * (probability * _require_decimal(odds) - 1.0)


def breakeven_probability(odds: float) -> float:
    """Probability needed for a bet at decimal odds to break even."""
    return implied_probability(odds)


def parlay_decimal(odds: Sequence[float]) -> float:
    """Combined decimal odds for independent parlay legs."""
    total = 1.0
    for value in odds:
        total *= _require_decimal(value)
    return total
