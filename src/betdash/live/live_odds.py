"""Normalize Flashscore odds and detect live value."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from betdash.markets.de_vig import implied_probs, is_sane_book
from betdash.tennis.live import (
    LiveState,
    handicap_probability,
    live_score_distribution,
    match_win_probability,
    set_total_over,
    set_win_probability,
)

_MARKET_BY_SCOPE: dict[str, dict[str, str]] = {
    "FULL_TIME": {
        "HOME_AWAY": "match_winner",
        "OVER_UNDER": "match_total",
        "ASIAN_HANDICAP": "game_handicap",
    },
    "FIRST_SET": {"HOME_AWAY": "set_winner", "OVER_UNDER": "set_total"},
    "SECOND_SET": {"HOME_AWAY": "set_winner", "OVER_UNDER": "set_total"},
    "THIRD_SET": {"HOME_AWAY": "set_winner", "OVER_UNDER": "set_total"},
}


@dataclass(frozen=True)
class OddsQuote:
    """One two-way market from one bookmaker."""

    bookmaker: str
    market: str
    scope: str
    line: float | None
    odds1: float
    odds2: float
    live: bool
    side1: str = "home"
    side2: str = "away"

    @property
    def key(self) -> str:
        return f"{self.market}:{self.line}" if self.line is not None else self.market

    def fair_probabilities(self) -> tuple[float, float]:
        p1, p2 = implied_probs([self.odds1, self.odds2])
        return float(p1), float(p2)

    def as_dict(self) -> dict[str, Any]:
        return {
            "bookmaker": self.bookmaker,
            "market": self.market,
            "scope": self.scope,
            "line": self.line,
            "side1": self.side1,
            "side2": self.side2,
            "odds1": self.odds1,
            "odds2": self.odds2,
            "live": self.live,
        }


@dataclass(frozen=True)
class ValueSignal:
    """A positive expected-value side of a two-way market."""

    bookmaker: str
    market: str
    scope: str
    line: float | None
    side: str
    odds: float
    model_probability: float
    market_probability: float
    edge: float
    kelly_fraction: float

    def as_dict(self) -> dict[str, Any]:
        return {
            "bookmaker": self.bookmaker,
            "market": self.market,
            "scope": self.scope,
            "line": self.line,
            "side": self.side,
            "odds": self.odds,
            "model_probability": round(self.model_probability, 4),
            "market_probability": round(self.market_probability, 4),
            "edge": round(self.edge, 4),
            "kelly_fraction": round(self.kelly_fraction, 4),
        }


def _market_key(scope: str, bet_type: str, line: float | None) -> str | None:
    scope_key = str(scope or "").upper()
    type_key = str(bet_type or "").upper()
    if type_key == "HOME_AWAY" and line is not None:
        return "game_handicap"
    return _MARKET_BY_SCOPE.get(scope_key, {}).get(type_key)


def normalize_odds(payload: Mapping[str, Any]) -> list[OddsQuote]:
    """Turn a Flashscore odds payload into paired two-way quotes.

    Selections are grouped by handicap line so a market's two sides are paired
    correctly even when several lines share one market entry. ``over``/``under``
    pairs keep their own labels; home/away pairs are used otherwise.
    """
    quotes: list[OddsQuote] = []
    for entry in payload.get("markets") or []:
        if not isinstance(entry, Mapping):
            continue
        bookmaker = entry.get("bookmaker") or {}
        book = str(bookmaker.get("name") or bookmaker.get("id") or "?")
        scope = str(entry.get("bet_scope") or "")
        bet_type = str(entry.get("bet_type") or "")
        live = bool(entry.get("has_live_betting"))
        by_line: dict[float | None, dict[str, Mapping[str, Any]]] = {}
        for selection in entry.get("selections") or []:
            if not isinstance(selection, Mapping) or not selection.get("is_active", True):
                continue
            raw_line = selection.get("handicap")
            try:
                line = None if raw_line is None else float(raw_line)
            except (TypeError, ValueError):
                continue
            side = str(selection.get("selection") or "").lower()
            by_line.setdefault(line, {})[side] = selection
        for line, sides in by_line.items():
            if "over" in sides or "under" in sides:
                first, second = sides.get("over"), sides.get("under")
                side1, side2 = "over", "under"
            else:
                first, second = sides.get("home"), sides.get("away")
                side1, side2 = "home", "away"
            if first is None or second is None:
                continue
            market = _market_key(scope, bet_type, line)
            if market is None:
                continue
            raw1 = first.get("value")
            raw2 = second.get("value")
            if raw1 is None or raw2 is None:
                continue
            try:
                odds1, odds2 = float(raw1), float(raw2)
            except (TypeError, ValueError):
                continue
            if odds1 <= 1.0 or odds2 <= 1.0:
                continue
            quotes.append(
                OddsQuote(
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
            )
    return quotes


def value_signals(
    quotes: list[OddsQuote],
    probabilities: Mapping[str, Mapping[str, float]],
    *,
    min_edge: float = 0.03,
    kelly_fraction: float = 0.25,
    live_only: bool = True,
) -> list[ValueSignal]:
    """Compare model probabilities with de-vigged bookmaker prices.

    ``probabilities`` maps a quote key (``match_winner`` or
    ``match_total:21.5``) or a market name to side probabilities labelled like
    the quote sides (``home``/``away``, ``over``/``under``; ``p1``/``p2`` are
    accepted as aliases). Only markets with a model probability are evaluated,
    stale quotes are skipped unless ``live_only`` is false, and only sides
    whose expected value clears ``min_edge`` are returned, sorted by edge.
    """
    signals: list[ValueSignal] = []
    for quote in quotes:
        if live_only and not quote.live:
            continue
        if not is_sane_book([quote.odds1, quote.odds2]):
            continue
        model = probabilities.get(quote.key) or probabilities.get(quote.market)
        if not model:
            continue
        market_p1, market_p2 = quote.fair_probabilities()
        for side, odds, p_market in (
            (quote.side1, quote.odds1, market_p1),
            (quote.side2, quote.odds2, market_p2),
        ):
            p_model = model.get(side)
            if p_model is None:
                alias = {"home": "p1", "away": "p2"}.get(side)
                p_model = model.get(alias) if alias else None
            if p_model is None:
                continue
            edge = p_model * odds - 1.0
            if edge < min_edge:
                continue
            kelly = max(0.0, edge / (odds - 1.0)) * kelly_fraction
            signals.append(
                ValueSignal(
                    bookmaker=quote.bookmaker,
                    market=quote.market,
                    scope=quote.scope,
                    line=quote.line,
                    side=side,
                    odds=odds,
                    model_probability=p_model,
                    market_probability=p_market,
                    edge=edge,
                    kelly_fraction=kelly,
                )
            )
    signals.sort(key=lambda signal: signal.edge, reverse=True)
    return signals


def _match_total_over(state: LiveState, dist: Mapping[Any, float], line: float) -> float:
    base = state.played_games_p1 + state.played_games_p2
    return sum(prob for atom, prob in dist.items() if base + sum(a + b for a, b in atom) > line)


def quote_probabilities(
    state: LiveState,
    p1_serve: float,
    p2_serve: float,
    quotes: list[OddsQuote],
) -> dict[str, dict[str, float]]:
    """Model probabilities for every quotable market, keyed by quote key.

    Asian handicap lines are stored from the home perspective, so both sides
    are complementary around ``-line``. Totals add the games of already
    completed sets, which the raw score distribution does not contain.
    """
    dist = live_score_distribution(state, p1_serve, p2_serve)
    out: dict[str, dict[str, float]] = {}
    for quote in quotes:
        if quote.market == "match_winner":
            p = match_win_probability(state, dist)
            out[quote.key] = {"home": p, "away": 1.0 - p}
        elif quote.market == "set_winner":
            p = set_win_probability(dist)
            out[quote.key] = {"home": p, "away": 1.0 - p}
        elif quote.market == "game_handicap" and quote.line is not None:
            p = handicap_probability(state, dist, -quote.line)
            out[quote.key] = {"home": p, "away": 1.0 - p}
        elif quote.market == "set_total" and quote.line is not None:
            p = set_total_over(dist, quote.line)
            out[quote.key] = {"over": p, "under": 1.0 - p}
        elif quote.market == "match_total" and quote.line is not None:
            p = _match_total_over(state, dist, quote.line)
            out[quote.key] = {"over": p, "under": 1.0 - p}
    return out
