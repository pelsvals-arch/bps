from __future__ import annotations

import pytest

from betdash.live.live_odds import (
    OddsQuote,
    normalize_odds,
    quote_probabilities,
    value_signals,
)
from betdash.tennis.live import LiveState

BOOK = {"id": 1, "name": "TestBook", "order": 1}


def _market(bet_type: str, scope: str, selections: list[dict], live: bool = True) -> dict:
    return {
        "bookmaker": BOOK,
        "bet_type": bet_type,
        "bet_scope": scope,
        "has_live_betting": live,
        "selections": selections,
    }


def _sel(side: str, value: float, handicap: float | None = None) -> dict:
    return {"selection": side, "value": value, "handicap": handicap, "is_active": True}


def _state(**kwargs: object) -> LiveState:
    defaults: dict[str, object] = {
        "sets_p1": 0,
        "sets_p2": 0,
        "games_p1": 0,
        "games_p2": 0,
        "points_p1": 0,
        "points_p2": 0,
        "first_server": 1,
    }
    defaults.update(kwargs)
    return LiveState(**defaults)  # type: ignore[arg-type]


def test_normalize_supports_totals_and_asian_handicap() -> None:
    payload = {
        "markets": [
            _market(
                "OVER_UNDER", "FULL_TIME", [_sel("over", 1.7, 21.5), _sel("under", 1.98, 21.5)]
            ),
            _market(
                "ASIAN_HANDICAP", "FULL_TIME", [_sel("home", 1.6, 1.5), _sel("away", 1.18, 1.5)]
            ),
        ]
    }
    quotes = normalize_odds(payload)
    assert [(q.market, q.line, q.side1, q.side2) for q in quotes] == [
        ("match_total", 21.5, "over", "under"),
        ("game_handicap", 1.5, "home", "away"),
    ]
    assert quotes[0].key == "match_total:21.5"


def test_quote_probabilities_cover_all_markets() -> None:
    quotes = [
        OddsQuote("B", "match_winner", "FULL_TIME", None, 1.9, 1.9, True),
        OddsQuote("B", "set_winner", "FIRST_SET", None, 1.9, 1.9, True),
        OddsQuote("B", "game_handicap", "FULL_TIME", 1.5, 1.9, 1.9, True),
        OddsQuote("B", "set_total", "FIRST_SET", 9.5, 1.9, 1.9, True, "over", "under"),
        OddsQuote("B", "match_total", "FULL_TIME", 21.5, 1.9, 1.9, True, "over", "under"),
    ]
    probs = quote_probabilities(_state(), 0.62, 0.62, quotes)
    assert set(probs) == {
        "match_winner",
        "set_winner",
        "game_handicap:1.5",
        "set_total:9.5",
        "match_total:21.5",
    }
    for entry in probs.values():
        assert sum(entry.values()) == pytest.approx(1.0)
        assert all(0.0 < p < 1.0 for p in entry.values())


def test_handicap_is_monotone_in_the_line() -> None:
    quotes = [
        OddsQuote("B", "game_handicap", "FULL_TIME", -0.5, 1.9, 1.9, True),
        OddsQuote("B", "game_handicap", "FULL_TIME", 0.5, 1.9, 1.9, True),
    ]
    probs = quote_probabilities(_state(games_p1=2, games_p2=1), 0.62, 0.62, quotes)
    # A positive handicap is more favourable to home than a negative one.
    assert probs["game_handicap:0.5"]["home"] > probs["game_handicap:-0.5"]["home"]


def test_match_total_includes_completed_sets() -> None:
    state = _state(sets_p1=1, sets_p2=0, played_games_p1=6, played_games_p2=4)
    quote = OddsQuote("B", "match_total", "FULL_TIME", 10.5, 1.9, 1.9, True, "over", "under")
    probs = quote_probabilities(state, 0.62, 0.62, [quote])
    # 10 completed games plus at least one more set is always over 10.5.
    assert probs["match_total:10.5"]["over"] == pytest.approx(1.0)


def test_value_signals_uses_line_key() -> None:
    quote = OddsQuote("B", "match_total", "FULL_TIME", 21.5, 1.7, 1.98, True, "over", "under")
    probabilities = {"match_total:21.5": {"over": 0.7, "under": 0.3}}
    signals = value_signals([quote], probabilities, min_edge=0.0)
    assert [s.side for s in signals] == ["over"]
    assert signals[0].edge == pytest.approx(0.7 * 1.7 - 1)
