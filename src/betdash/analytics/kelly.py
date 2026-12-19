"""Kelly criterion bet sizing for optimal stake allocation."""

from __future__ import annotations

import math


def kelly_fraction(win_prob: float, odds_decimal: float, fraction: float = 0.25) -> float:
    """Calculate fractional Kelly bet size.

    Args:
        win_prob: Probability of winning (model confidence)
        odds_decimal: Decimal odds offered (> 1.0)
        fraction: Fraction of full Kelly to use (default quarter-Kelly)

    Returns:
        Fraction of bankroll to wager (0-1), or 0 if negative edge or invalid input
    """
    if not (math.isfinite(win_prob) and math.isfinite(odds_decimal)):
        return 0.0
    if win_prob <= 0 or win_prob >= 1:
        return 0.0
    b = odds_decimal - 1.0
    if b <= 0:
        return 0.0
    c = 1.0 - win_prob
    f_star = (win_prob * b - c) / b
    if f_star < 0:
        return 0.0
    return f_star * fraction


def expected_value(win_prob: float, odds_decimal: float, stake: float = 10) -> float:
    """Calculate expected value of a bet."""
    win_amount = stake * (odds_decimal - 1.0)
    loss_amount = stake
    return win_prob * win_amount - (1 - win_prob) * loss_amount
