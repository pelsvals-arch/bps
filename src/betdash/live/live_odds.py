"""Normalize Flashscore odds and detect live value."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from betdash.markets.de_vig import implied_probs

_MARKET_BY_SCOPE: dict[str, dict[str, str]] = {
    "FULL_TIME": {"HOME_AWAY": "match_winner", "OVER_UNDER": "match_total"},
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

    def fair_probabilities(self) -> tuple[float, float]:
        p1, p2 = implied_probs([self.odds1, self.odds2])
        return float(p1), float(p2)

    def as_dict(self) -> dict[str, Any]:
        return {
            "bookmaker": self.bookmaker,
            "market": self.market,
            "scope": self.scope,
            "line": self.line,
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

    Selections are grouped by handicap line so a market's home/away sides are
    paired correctly even when several lines share one market entry.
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
            home, away = sides.get("home"), sides.get("away")
            if home is None or away is None:
                continue
            market = _market_key(scope, bet_type, line)
            if market is None:
                continue
            try:
                odds1, odds2 = float(home.get("value")), float(away.get("value"))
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

    ``probabilities`` maps a market name (``match_winner``, ``set_winner`` ...)
    to ``{"p1": ..., "p2": ...}``. Only markets with a model probability are
    evaluated, and only sides whose expected value clears ``min_edge`` are
    returned, sorted by edge descending. Stale pre-match quotes are ignored
    unless ``live_only`` is False.
    """
    signals: list[ValueSignal] = []
    for quote in quotes:
        if live_only and not quote.live:
            continue
        model = probabilities.get(quote.market)
        if not model:
            continue
        p1 = float(model.get("p1", 0.5))
        p2 = float(model.get("p2", 1.0 - p1))
        market_p1, market_p2 = quote.fair_probabilities()
        for side, p_model, p_market, odds in (
            ("home", p1, market_p1, quote.odds1),
            ("away", p2, market_p2, quote.odds2),
        ):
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
