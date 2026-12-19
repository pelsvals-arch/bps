"""
Kelly-optimised stake sizing.

Uses the fractional-Kelly formula:
    f* = (b·p − q) / b
where p is win probability, q = 1-p loss probability, b = decimal odds – 1.
Negative or zero edge returns 0. Fraction parameter scales down full Kelly
to reduce variance while retaining most of the long-run growth benefit.
"""

from __future__ import annotations

import math
from typing import NamedTuple


class StakeResult(NamedTuple):
    fraction: float  # fraction of bankroll to stake (0..fraction)
    amount: float  # absolute stake
    edge_pct: float | None  # implied edge from odds vs model prob
    fair_odds: float | None  # inverse of model prob


def kelly_fraction(
    win_prob: float, odds_decimal: float, fraction: float = 1.0, clamp: bool = True
) -> float:
    """Compute fractional Kelly bet size.

    Args:
        win_prob: Model confidence [0, 1].
        odds_decimal: Decimal odds offered by bookmaker (> 1).
        fraction: Scaling factor applied to full Kelly (default 1.0 = full).
            Common practical values are 0.25–0.75.
        clamp: If True and computed f* < 0 return 0 instead of negative.

    Returns:
        Fraction of bankroll to wager; never negative when clamp=True.
    """
    if not (0 <= win_prob <= 1):
        raise ValueError(f"win_prob must be in [0,1], got {win_prob}")
    if odds_decimal is None or odds_decimal <= 1.0:
        raise ValueError(f"odds must be > 1.0, got {odds_decimal}")

    b = odds_decimal - 1.0
    q = 1.0 - win_prob
    raw = (b * win_prob - q) / b

    if fraction <= 0:
        return 0.0
    if fraction > 1:
        # Guard against unreasonable scaling
        fraction = 1.0

    result = raw * fraction
    if math.isnan(result) or math.isinf(result):
        return 0.0
    if clamp:
        return max(0.0, result)
    return result


def fair_odds_from_prob(win_prob: float) -> float | None:
    """Convert model confidence to fair decimal odds."""
    if win_prob is None or not (0 < win_prob < 1):
        return None
    return 1.0 / win_prob


def edge_pct(model_prob: float, offered_odds: float, market_margin: float = 0.05) -> float | None:
    """
    Estimate implied edge.
    Edge = model probability vs fair odds adjusted for typical bookmaker margin.

    Args:
        model_prob: Predicted win probability in [0,1].
        offered_odds: Decimal odds offered by the bookmaker.
        market_margin: Assumed bookmaker profit margin to strip before comparing.
            Default 5% which is common on tennis main markets.
    """
    if model_prob is None or offered_odds is None:
        return None
    if not (0 < model_prob < 1):
        return None
    # Remove assumed margin from offered odds (conservative: lower effective odds)
    adjusted_offered = offered_odds * (1.0 - market_margin)
    edge = (model_prob * adjusted_offered - 1.0) * 100
    return edge


def stake_size(
    bankroll: float,
    model_prob: float,
    offered_odds: float,
    kelly_frac: float = 0.25,
    max_fraction: float = 0.10,
    min_stake: float = 5.0,
) -> StakeResult:
    """
    Full stake computation pipeline.

    Args:
        bankroll: Current available balance.
        model_prob: Model confidence [0,1].
        offered_odds: Bookmaker decimal odds.
        kelly_frac: Kelly fraction multiplier.
        max_fraction: Hard cap regardless of model output.
        min_stake: Minimum acceptable stake; below this returns zero stake.

    Returns:
        StakeResult with computed fraction/amount/edge/fair odds.
    """
    fair = fair_odds_from_prob(model_prob)
    edge = edge_pct(model_prob, offered_odds)

    raw_kelly = kelly_fraction(model_prob, offered_odds, kelly_frac)
    capped = min(raw_kelly, max_fraction)

    amount = round(bankroll * capped, 2)
    if amount < min_stake:
        return StakeResult(0.0, 0.0, edge, fair)

    return StakeResult(capped, amount, edge, fair)
