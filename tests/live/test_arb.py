from __future__ import annotations

import pytest

from betdash.live.arb import arbitrage, best_prices, detect_middle_windows
from betdash.live.live_odds import OddsQuote


def _quote(
    book: str,
    market: str,
    odds1: float,
    odds2: float,
    *,
    line: float | None = None,
    live: bool = True,
    side1: str = "home",
    side2: str = "away",
    scope: str = "FULL_TIME",
) -> OddsQuote:
    return OddsQuote(
        bookmaker=book,
        market=market,
        scope=scope,
        line=line,
        odds1=odds1,
        odds2=odds2,
        live=live,
        side1=side1,
        side2=side2,
    )


def test_best_prices_choose_highest_odds_per_side() -> None:
    quotes = [
        _quote("A", "match_winner", 2.0, 2.1),
        _quote("B", "match_winner", 2.2, 1.9),
        _quote("C", "match_winner", 1.8, 2.4),
    ]
    result = best_prices(quotes)
    assert result["match_winner"]["home"]["bookmaker"] == "B"
    assert result["match_winner"]["home"]["odds"] == 2.2
    assert result["match_winner"]["away"]["bookmaker"] == "C"
    assert result["match_winner"]["away"]["odds"] == 2.4


def test_best_prices_respect_line_and_live_filter() -> None:
    quotes = [
        _quote("A", "match_total", 1.8, 1.9, line=21.5, side1="over", side2="under"),
        _quote("B", "match_total", 2.0, 2.0, line=21.5, side1="over", side2="under"),
        _quote("C", "match_total", 9.0, 9.0, line=22.5, side1="over", side2="under"),
        _quote("D", "match_winner", 9.0, 9.0, live=False),
    ]
    result = best_prices(quotes)
    assert result["match_total:21.5"]["over"]["bookmaker"] == "B"
    assert "match_total:22.5" in result
    assert "match_winner" not in result
    assert all(item["live"] for market in result.values() for item in market.values())


def test_arbitrage_detected_when_implied_sum_below_one() -> None:
    # 1/2.10 + 1/2.10 = 0.9524 -> guaranteed return
    quotes = [
        _quote("A", "match_winner", 2.1, 1.5),
        _quote("B", "match_winner", 1.5, 2.1),
    ]
    signals = arbitrage(quotes)
    assert len(signals) == 1
    signal = signals[0]
    assert signal["market"] == "match_winner"
    assert signal["sides"]["home"]["bookmaker"] == "A"
    assert signal["sides"]["away"]["bookmaker"] == "B"
    assert signal["implied_sum"] == pytest.approx(2 / 2.1)
    assert signal["profit_rate"] == pytest.approx(1 / (2 / 2.1) - 1)
    assert signal["stake_fractions"] == pytest.approx([0.5, 0.5])


def test_no_arbitrage_when_implied_sum_above_one() -> None:
    quotes = [
        _quote("A", "match_winner", 1.9, 1.9),
        _quote("B", "match_winner", 1.9, 1.9),
    ]
    assert arbitrage(quotes) == []


def test_arbitrage_ignores_stale_quotes_and_no_arb_when_sum_above_one() -> None:
    quotes = [
        _quote("A", "match_winner", 2.1, 2.1, live=False),
        _quote("B", "match_winner", 1.5, 1.5),
    ]
    assert arbitrage(quotes) == []
    assert len(arbitrage(quotes, live_only=False)) == 1


def test_arbitrage_skips_markets_with_a_single_side() -> None:
    # Both quoted outcomes collapse onto the same side, so the market is not two-way.
    quotes = [_quote("A", "match_winner", 2.1, 2.1, side1="home", side2="home")]
    assert arbitrage(quotes) == []


def test_middle_windows_skip_stale_and_non_over_under_quotes() -> None:
    quotes = [
        _quote("A", "match_total", 1.9, 2.0, line=20.5, side1="over", side2="under", live=False),
        _quote("B", "match_total", 2.0, 1.9, line=22.5, side1="yes", side2="no"),
    ]
    assert detect_middle_windows(quotes) == []


def test_detect_middle_windows_for_totals() -> None:
    quotes = [
        _quote(
            "A",
            "match_total",
            1.9,
            2.0,
            line=20.5,
            side1="over",
            side2="under",
            scope="FULL_TIME",
        ),
        _quote(
            "B",
            "match_total",
            2.0,
            1.9,
            line=22.5,
            side1="over",
            side2="under",
            scope="FULL_TIME",
        ),
    ]
    windows = detect_middle_windows(quotes)
    assert len(windows) == 1
    window = windows[0]
    assert window["market"] == "match_total"
    assert window["low_line"] == 20.5
    assert window["high_line"] == 22.5
    assert window["range"] == "(20.5, 22.5)"
    assert window["guaranteed"] is False


def test_no_middle_window_without_line_gap() -> None:
    quotes = [
        _quote("A", "match_total", 2.0, 2.0, line=21.5, side1="over", side2="under"),
        _quote("B", "match_total", 2.0, 2.0, line=21.5, side1="over", side2="under"),
    ]
    assert detect_middle_windows(quotes) == []
