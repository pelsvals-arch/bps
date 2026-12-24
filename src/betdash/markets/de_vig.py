"""De-vig utilities for normalizing bookmaker margins.

These functions remove bookmaker overround to produce benchmark probabilities.
They are not "true" probabilities.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

# A single two-way book normally sums to ~1.02-1.12 implied probability.
# Values below the floor are stale/mismatched sides (or an arbitrage), while
# values above the ceiling are corrupt prices; both would de-vig into a fake
# market probability. The window is deliberately wide so 3-way markets
# (~1.05-1.08) and generous tennis prices still pass.
MIN_SANE_BOOK_SUM = 0.98
MAX_SANE_BOOK_SUM = 1.25


def _validate_odds(odds: Sequence[float]) -> list[float]:
    values = [float(o) for o in odds]
    if not values:
        return []
    if any((not math.isfinite(o)) or o <= 1.0 for o in values):
        raise ValueError("odds must be finite and greater than 1.0")
    return values


def overround(odds: Sequence[float]) -> float:
    """Return bookmaker margin (sum of raw implied probs minus 1)."""
    values = _validate_odds(odds)
    if not values:
        return 0.0
    return sum(1.0 / o for o in values) - 1.0


def implied_probs(odds: list[float]) -> list[float]:
    """Normalize inverse decimal odds so probabilities sum to 1.

    This removes the bookmaker margin proportionally across outcomes.
    """
    values = _validate_odds(odds)
    if not values:
        return []

    inverses = [1.0 / o for o in values]
    total = sum(inverses)
    if total <= 0:
        raise ValueError("invalid odds total")
    return [inv / total for inv in inverses]


def is_sane_book(
    odds: Sequence[float],
    *,
    min_sum: float = MIN_SANE_BOOK_SUM,
    max_sum: float = MAX_SANE_BOOK_SUM,
) -> bool:
    """Return whether quoted odds form a plausible bookmaker market.

    The raw implied-probability sum (``1 + overround``) must be finite and
    inside ``[min_sum, max_sum]``. Invalid odds, empty input or wildly
    out-of-band prices return False so stale/mismatched sides do not produce
    fake de-vigged probabilities or value edges.
    """
    try:
        values = _validate_odds(odds)
    except (TypeError, ValueError):
        return False
    if len(values) < 2:
        return False
    implied_sum = sum(1.0 / value for value in values)
    return math.isfinite(implied_sum) and min_sum <= implied_sum <= max_sum


def proportional(odds: Sequence[float]) -> list[float]:
    """Alias for proportional (multiplicative) de-vigging."""
    return implied_probs(list(odds))


def fair_odds(odds: Sequence[float], *, method: str = "proportional") -> list[float]:
    """Return de-vigged fair decimal odds for the given prices."""
    probs = devig_probs(odds, method=method)
    return [1.0 / p for p in probs]


def power(odds: Sequence[float], *, tol: float = 1e-12, max_iter: int = 200) -> list[float]:
    """Power-method de-vigging.

    Solves for k such that sum((1/odds_i)^k) == 1. This handles favorite-longshot
    bias better than proportional normalization. Falls back to proportional when
    there is no margin or the input is degenerate.
    """
    values = _validate_odds(odds)
    if not values:
        return []
    raw = [1.0 / o for o in values]
    total = sum(raw)
    if total <= 0:
        raise ValueError("invalid odds total")
    if abs(total - 1.0) <= tol:
        return [r / total for r in raw]
    # For total > 1 (normal margin), k > 1. For total < 1 (overbroke), k in (0,1).
    if total > 1.0:
        lo, hi = 1.0, 2.0
        while sum(r**hi for r in raw) > 1.0:
            hi *= 2.0
            if hi > 10_000:
                return proportional(values)
    else:
        lo, hi = 0.0, 1.0
    for _ in range(max_iter):
        mid = (lo + hi) / 2.0
        s = sum(r**mid for r in raw)
        if abs(s - 1.0) <= tol:
            probs = [r**mid for r in raw]
            norm = sum(probs)
            return [p / norm for p in probs]
        if s > 1.0:
            lo = mid
        else:
            hi = mid
    probs = [r ** ((lo + hi) / 2.0) for r in raw]
    norm = sum(probs)
    return [p / norm for p in probs]


def shin(odds: Sequence[float], *, tol: float = 1e-12, max_iter: int = 200) -> list[float]:
    """Shin (1993) de-vigging.

    Solves for insider-trading parameter z in [0, 1):
        sum((sqrt(z^2 + 4*(1-z)*pi_i^2/S) - z) / (2*(1-z))) = 1
    where pi_i are raw implied probabilities and S=sum(pi_i).
    Falls back to proportional when margin is zero/negative or numeric solve fails.
    """
    values = _validate_odds(odds)
    if not values:
        return []
    raw = [1.0 / o for o in values]
    s = sum(raw)
    if s <= 0:
        raise ValueError("invalid odds total")
    if s <= 1.0 + tol:
        return [r / s for r in raw]

    def f(z: float) -> float:
        if z >= 1.0 - 1e-15:
            return -1.0
        denom = 2.0 * (1.0 - z)
        return (
            sum((math.sqrt(z * z + 4.0 * (1.0 - z) * (r * r) / s) - z) / denom for r in raw) - 1.0
        )

    lo, hi = 0.0, min(0.999999999, 1.0 - 1e-9)
    flo = f(lo)
    fhi = f(hi)
    if flo == 0.0:
        z = lo
    elif fhi > 0.0:
        # Extremely pathological margin; fall back safely.
        return proportional(values)
    else:
        z = 0.0
        for _ in range(max_iter):
            mid = (lo + hi) / 2.0
            fm = f(mid)
            if abs(fm) <= tol or (hi - lo) <= tol:
                z = mid
                break
            if fm > 0.0:
                lo = mid
            else:
                hi = mid
        else:
            z = (lo + hi) / 2.0

    denom = 2.0 * (1.0 - z)
    probs = [(math.sqrt(z * z + 4.0 * (1.0 - z) * (r * r) / s) - z) / denom for r in raw]
    norm = sum(probs)
    if norm <= 0:
        return proportional(values)
    return [p / norm for p in probs]


def devig_probs(odds: Sequence[float], *, method: str = "proportional") -> list[float]:
    """De-vig odds with the selected method.

    Methods: proportional (default), power, shin.
    """
    method_name = str(method).strip().lower()
    if method_name in {"proportional", "multiplicative", "basic"}:
        return proportional(odds)
    if method_name == "power":
        return power(odds)
    if method_name == "shin":
        return shin(odds)
    raise ValueError(f"unknown de-vig method: {method}")
