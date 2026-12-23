from __future__ import annotations

import pytest

from betdash.live.live_odds import OddsQuote, normalize_odds, value_signals

BOOK = {"id": 1, "name": "TestBook", "order": 1}


def _market(
    bet_type: str,
    scope: str,
    selections: list[dict],
    live: bool = True,
    bookmaker: dict | None = None,
) -> dict:
    return {
        "bookmaker": bookmaker or BOOK,
        "bet_type": bet_type,
        "bet_scope": scope,
        "has_live_betting": live,
        "selections": selections,
    }


def _selection(side: str, value: float, handicap: float | None = None, active: bool = True) -> dict:
    return {
        "selection": side,
        "value": value,
        "opening_value": value,
        "handicap": handicap,
        "score": None,
        "is_active": active,
    }


def _payload(*markets: dict) -> dict:
    return {"markets": list(markets)}


def test_normalize_maps_scopes_and_lines() -> None:
    payload = _payload(
        _market("HOME_AWAY", "FULL_TIME", [_selection("home", 1.8), _selection("away", 2.1)]),
        _market("HOME_AWAY", "FIRST_SET", [_selection("home", 2.0), _selection("away", 1.9)]),
        _market(
            "HOME_AWAY",
            "FULL_TIME",
            [_selection("home", 1.9, -2.5), _selection("away", 1.9, -2.5)],
        ),
        _market(
            "OVER_UNDER",
            "FIRST_SET",
            [_selection("home", 1.85, 9.5), _selection("away", 1.95, 9.5)],
        ),
    )
    quotes = normalize_odds(payload)
    assert [(q.market, q.line) for q in quotes] == [
        ("match_winner", None),
        ("set_winner", None),
        ("game_handicap", -2.5),
        ("set_total", 9.5),
    ]
    assert quotes[0].fair_probabilities() == pytest.approx((0.5385, 0.4615), abs=1e-4)


def test_normalize_skips_unknown_incomplete_and_inactive() -> None:
    payload = _payload(
        _market("HOME_AWAY", "UNKNOWN_SCOPE", [_selection("home", 1.8), _selection("away", 2.1)]),
        _market("UNKNOWN_TYPE", "FULL_TIME", [_selection("home", 1.8), _selection("away", 2.1)]),
        _market("HOME_AWAY", "FULL_TIME", [_selection("home", 1.8)]),
        _market(
            "HOME_AWAY",
            "FULL_TIME",
            [_selection("home", 1.8, active=False), _selection("away", 2.1)],
        ),
        _market("HOME_AWAY", "FULL_TIME", [_selection("home", 1.0), _selection("away", 2.1)]),
    )
    assert normalize_odds(payload) == []


def test_normalize_pairs_selections_by_line() -> None:
    payload = _payload(
        _market(
            "HOME_AWAY",
            "FULL_TIME",
            [
                _selection("home", 1.7, -3.5),
                _selection("away", 2.2, -3.5),
                _selection("home", 2.2, 3.5),
                _selection("away", 1.7, 3.5),
            ],
        )
    )
    quotes = normalize_odds(payload)
    assert [(q.line, q.odds1, q.odds2) for q in quotes] == [
        (-3.5, 1.7, 2.2),
        (3.5, 2.2, 1.7),
    ]


def test_value_signals_finds_positive_edge() -> None:
    quote = OddsQuote("Book", "match_winner", "FULL_TIME", None, 2.2, 1.75, True)
    signals = value_signals(
        [quote], {"match_winner": {"p1": 0.6, "p2": 0.4}}, min_edge=0.03, kelly_fraction=0.25
    )
    assert len(signals) == 1
    signal = signals[0]
    assert signal.side == "home"
    assert signal.edge == pytest.approx(0.32)
    assert signal.kelly_fraction == pytest.approx(0.25 * 0.32 / 1.2)
    assert signal.market_probability == pytest.approx(1 / 2.2 / (1 / 2.2 + 1 / 1.75))


def test_value_signals_respects_min_edge_and_missing_market() -> None:
    quote = OddsQuote("Book", "match_winner", "FULL_TIME", None, 2.2, 1.75, True)
    market_p1, market_p2 = quote.fair_probabilities()
    assert value_signals([quote], {"match_winner": {"p1": market_p1, "p2": market_p2}}) == []
    assert value_signals([quote], {"set_winner": {"p1": 0.9, "p2": 0.1}}) == []
    assert value_signals([quote], {"match_winner": {"p1": 0.52, "p2": 0.48}}, min_edge=0.2) == []


def test_value_signals_skips_stale_quotes_by_default() -> None:
    stale = OddsQuote("Book", "match_winner", "FULL_TIME", None, 2.6, 1.6, False)
    probabilities = {"match_winner": {"p1": 0.55, "p2": 0.45}}
    assert value_signals([stale], probabilities) == []
    assert len(value_signals([stale], probabilities, live_only=False)) == 1


def test_value_signals_sorted_by_edge() -> None:
    quotes = [
        OddsQuote("A", "match_winner", "FULL_TIME", None, 2.0, 1.9, True),
        OddsQuote("B", "match_winner", "FULL_TIME", None, 2.6, 1.6, True),
    ]
    signals = value_signals(quotes, {"match_winner": {"p1": 0.55, "p2": 0.45}}, min_edge=0.0)
    assert [s.bookmaker for s in signals] == ["B", "A"]
    assert signals[0].edge >= signals[1].edge


def test_value_signal_as_dict_rounds_floats() -> None:
    quote = OddsQuote("Book", "match_winner", "FULL_TIME", None, 2.2, 1.75, True)
    signal = value_signals([quote], {"match_winner": {"p1": 0.6, "p2": 0.4}})[0]

    assert signal.as_dict() == {
        "bookmaker": "Book",
        "market": "match_winner",
        "scope": "FULL_TIME",
        "line": None,
        "side": "home",
        "odds": 2.2,
        "model_probability": 0.6,
        "market_probability": round(signal.market_probability, 4),
        "edge": round(signal.edge, 4),
        "kelly_fraction": round(signal.kelly_fraction, 4),
    }


def test_value_signals_skips_quotes_with_implausible_overround() -> None:
    payload = _payload(
        _market("HOME_AWAY", "FULL_TIME", [_selection("home", 2.5), _selection("away", 2.5)]),
        _market("HOME_AWAY", "FULL_TIME", [_selection("home", 1.01), _selection("away", 1.01)]),
        _market("HOME_AWAY", "FULL_TIME", [_selection("home", 1.8), _selection("away", 2.1)]),
    )
    # Raw parsing keeps every quote for informational/arbitrage tooling.
    quotes = normalize_odds(payload)
    assert [(q.odds1, q.odds2) for q in quotes] == [
        (2.5, 2.5),
        (1.01, 1.01),
        (1.8, 2.1),
    ]
    # De-vig/value evaluation drops the stale and corrupt books.
    probabilities = {"match_winner": {"p1": 0.6, "p2": 0.4}}
    signals = value_signals(quotes, probabilities)
    assert [signal.bookmaker for signal in signals] == ["TestBook"]
    assert signals[0].odds == pytest.approx(1.8)


def test_value_signals_rejects_directly_constructed_implausible_quotes() -> None:
    stale = OddsQuote("Book", "match_winner", "FULL_TIME", None, 2.5, 2.5, True)
    corrupt = OddsQuote("Book", "match_winner", "FULL_TIME", None, 1.01, 1.01, True)
    probabilities = {"match_winner": {"p1": 0.6, "p2": 0.4}}
    assert value_signals([stale, corrupt], probabilities) == []


def test_normalize_skips_non_mapping_market_entries() -> None:
    assert normalize_odds({"markets": [42, None]}) == []


def test_normalize_skips_unparseable_handicap_and_missing_values() -> None:
    payload = _payload(
        _market("HOME_AWAY", "FULL_TIME", [dict(_selection("home", 1.8), handicap="x")]),
        _market("HOME_AWAY", "FULL_TIME", [dict(_selection("home", 1.8), handicap=[1])]),
        _market(
            "HOME_AWAY",
            "FULL_TIME",
            [dict(_selection("home", 1.8), value=None), _selection("away", 2.1)],
        ),
        _market(
            "HOME_AWAY",
            "FULL_TIME",
            [dict(_selection("home", 1.8), value="oops"), _selection("away", 2.1)],
        ),
    )

    assert normalize_odds(payload) == []


def test_value_signals_skips_side_without_model_probability() -> None:
    quote = OddsQuote("Book", "match_winner", "FULL_TIME", None, 2.2, 1.75, True)

    signals = value_signals([quote], {"match_winner": {"p1": 0.6}})

    assert [s.side for s in signals] == ["home"]
