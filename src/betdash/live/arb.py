"""Cross-book best-price and arbitrage checks from local quotes.

This module is informational only: it never places bets or calls external
betting APIs.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from typing import Any

from betdash.live.live_odds import OddsQuote


def _price_payload(quote: OddsQuote, odds: float, side: str) -> dict[str, Any]:
    return {
        "bookmaker": quote.bookmaker,
        "odds": odds,
        "side": side,
        "line": quote.line,
        "market": quote.market,
        "scope": quote.scope,
        "live": quote.live,
    }


def best_prices(
    quotes: Sequence[OddsQuote], *, live_only: bool = True
) -> dict[str, dict[str, dict[str, Any]]]:
    """Return the best decimal price per outcome for every market/line."""
    grouped: dict[str, dict[str, dict[str, Any]]] = {}
    for quote in quotes:
        if live_only and not quote.live:
            continue
        bucket = grouped.setdefault(quote.key, {})
        for side, odds in ((quote.side1, quote.odds1), (quote.side2, quote.odds2)):
            current = bucket.get(side)
            if current is None or odds > float(current["odds"]):
                bucket[side] = _price_payload(quote, odds, side)
    return grouped


def arbitrage(
    quotes: Sequence[OddsQuote], *, min_profit: float = 0.0, live_only: bool = True
) -> list[dict[str, Any]]:
    """Detect two-way arbitrage using the best price on each side.

    ``profit_rate`` is ``1 / sum(1 / odds) - 1``. Stake fractions are expressed
    as a share of the total stake; they sum to one and are informational only.
    """
    signals: list[dict[str, Any]] = []
    for key, sides in best_prices(quotes, live_only=live_only).items():
        if len(sides) != 2:
            continue
        first, second = list(sides.values())[:2]
        odds1, odds2 = float(first["odds"]), float(second["odds"])
        implied_sum = 1.0 / odds1 + 1.0 / odds2
        profit_rate = 1.0 / implied_sum - 1.0
        if profit_rate + 1e-12 < min_profit:
            continue
        stake1 = (1.0 / odds1) / implied_sum
        stake2 = (1.0 / odds2) / implied_sum
        signals.append(
            {
                "key": key,
                "market": first["market"],
                "scope": first["scope"],
                "line": first["line"],
                "sides": {str(item["side"]): item for item in (first, second)},
                "implied_sum": implied_sum,
                "profit_rate": profit_rate,
                "stake_fractions": [stake1, stake2],
            }
        )
    signals.sort(key=lambda item: float(item["profit_rate"]), reverse=True)
    return signals


def detect_middle_windows(
    quotes: Sequence[OddsQuote], *, live_only: bool = True
) -> list[dict[str, Any]]:
    """Find over/under line windows where both sides can win.

    A window exists when a lower over line and a higher under line are both
    available (for example over 20.5 and under 22.5). ``guaranteed`` is true
    only when the two prices themselves form an arbitrage.
    """
    totals: dict[tuple[str, str], dict[str, dict[float, dict[str, Any]]]] = defaultdict(
        lambda: {"over": {}, "under": {}}
    )
    for quote in quotes:
        if live_only and not quote.live:
            continue
        if quote.market not in {"match_total", "set_total"} or quote.line is None:
            continue
        group = totals[(quote.market, quote.scope)]
        for side, odds in ((quote.side1, quote.odds1), (quote.side2, quote.odds2)):
            if side not in {"over", "under"}:
                continue
            best = group[side].get(quote.line)
            if best is None or odds > float(best["odds"]):
                group[side][quote.line] = _price_payload(quote, odds, side)

    windows: list[dict[str, Any]] = []
    for (market, scope), sides in totals.items():
        for low_line, over in sides["over"].items():
            for high_line, under in sides["under"].items():
                if high_line <= low_line:
                    continue
                implied_sum = 1.0 / float(over["odds"]) + 1.0 / float(under["odds"])
                windows.append(
                    {
                        "key": f"{market}:{low_line}/{high_line}",
                        "market": market,
                        "scope": scope,
                        "low_line": low_line,
                        "high_line": high_line,
                        "range": f"({low_line}, {high_line})",
                        "over": over,
                        "under": under,
                        "implied_sum": implied_sum,
                        "guaranteed": implied_sum < 1.0,
                    }
                )
    windows.sort(key=lambda item: float(item["implied_sum"]))
    return windows


def quote_report(quotes: Sequence[OddsQuote], *, live_only: bool = True) -> dict[str, Any]:
    """Combine best prices, arbitrage and middle windows into one payload."""
    return {
        "best_prices": best_prices(quotes, live_only=live_only),
        "arbitrage": arbitrage(quotes, live_only=live_only),
        "middle_windows": detect_middle_windows(quotes, live_only=live_only),
    }
