"""Market pricing and serve-statistics helpers for live tennis forecasts."""

from __future__ import annotations

import math
from typing import Any

from betdash.tennis.live import (
    LiveState,
    live_score_distribution,
    live_state_from_flashscore,
    match_win_probability,
    serve_priors_from_match_probability,
    set_win_probability,
    update_serve_probability,
)

_POINT_LABELS = {"0": 0, "15": 1, "30": 2, "40": 3, "AD": 4, "A": 4}


def _point_pair(text: str) -> tuple[int, int] | None:
    """Parse ``"15:30"`` (or a numeric tiebreak score) into two point counts."""
    parts = text.strip().split(":")
    if len(parts) != 2:
        return None
    values: list[int] = []
    for part in parts:
        key = part.strip().upper()
        if key in _POINT_LABELS:
            values.append(_POINT_LABELS[key])
            continue
        try:
            values.append(int(key))
        except ValueError:
            return None
    return values[0], values[1]


def _point_winner(previous: tuple[int, int], current: tuple[int, int]) -> int | None:
    """Return 1/2 for the side that won the point, from consecutive scores."""
    if current[0] > previous[0]:
        return 1
    if current[1] > previous[1]:
        return 2
    if current[0] < previous[0]:
        return 2
    if current[1] < previous[1]:
        return 1
    return None


def serve_observations_from_point_by_point(
    games: list[dict[str, Any]],
) -> dict[int, tuple[int, int]]:
    """Count serve points won/played per side (1=home, 2=away).

    The feed may omit the final point of a completed game, so the counts are a
    lower bound; the Beta prior in :func:`update_serve_probability` absorbs it.
    """
    counts = {1: [0, 0], 2: [0, 0]}
    for game in games:
        server = 1 if game.get("server") == "home" else 2 if game.get("server") == "away" else None
        if server is None:
            continue
        previous = (0, 0)
        for point in game.get("points") or []:
            if not isinstance(point, dict):
                continue
            current = _point_pair(str(point.get("score") or ""))
            if current is None:
                continue
            winner = _point_winner(previous, current)
            if winner is not None:
                counts[server][1] += 1
                if winner == server:
                    counts[server][0] += 1
            previous = current
    return {1: (counts[1][0], counts[1][1]), 2: (counts[2][0], counts[2][1])}


def games_from_point_by_point(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten the games of a Flashscore point-by-point payload."""
    games: list[dict[str, Any]] = []
    for item in payload.get("sets") or []:
        if isinstance(item, dict):
            games.extend(game for game in item.get("games") or [] if isinstance(game, dict))
    if games:
        return games
    return [game for game in payload.get("games") or [] if isinstance(game, dict)]


def find_match(payload: object, match_id: str) -> dict[str, Any] | None:
    """Find a match dict by id anywhere in a Flashscore response."""
    if isinstance(payload, dict):
        if str(payload.get("id")) == match_id:
            return payload
        for value in payload.values():
            found = find_match(value, match_id)
            if found is not None:
                return found
    elif isinstance(payload, list):
        for item in payload:
            found = find_match(item, match_id)
            if found is not None:
                return found
    return None


def _distribution_summary(values: dict[int, float]) -> dict[str, Any]:
    """Mean, percentiles and over probabilities for an integer distribution."""
    total = sum(values.values())
    if total <= 0:
        return {"mean": None, "p10": None, "p50": None, "p90": None, "over": {}}
    items = sorted(values.items())
    mean = sum(value * prob for value, prob in items) / total

    def quantile(q: float) -> int:
        target = q * total
        cumulative = 0.0
        for value, prob in items:
            cumulative += prob
            if cumulative >= target:
                return value
        return items[-1][0]

    q10, q50, q90 = quantile(0.1), quantile(0.5), quantile(0.9)
    lines = sorted({math.floor(q10) + 0.5, math.floor(q50) + 0.5, math.floor(q90) + 0.5})
    over = {f"{line:.1f}": round(sum(p for v, p in items if v > line) / total, 4) for line in lines}
    return {"mean": round(mean, 3), "p10": q10, "p50": q50, "p90": q90, "over": over}


def market_report(state: LiveState, p1_serve: float, p2_serve: float) -> dict[str, Any]:
    """Price the five main live markets from one exact score distribution."""
    dist = live_score_distribution(state, p1_serve, p2_serve)
    base_games = state.played_games_p1 + state.played_games_p2
    base_margin = state.played_games_p1 - state.played_games_p2
    set_totals: dict[int, float] = {}
    match_totals: dict[int, float] = {}
    margins: dict[int, float] = {}
    for atom, prob in dist.items():
        current = atom[0]
        set_games = current[0] + current[1]
        set_totals[set_games] = set_totals.get(set_games, 0.0) + prob
        total = base_games + sum(a + b for a, b in atom)
        match_totals[total] = match_totals.get(total, 0.0) + prob
        margin = base_margin + sum(a - b for a, b in atom)
        margins[margin] = margins.get(margin, 0.0) + prob
    match_p = match_win_probability(state, dist)
    set_p = set_win_probability(dist)
    return {
        "state": {
            "sets": [state.sets_p1, state.sets_p2],
            "games": [state.games_p1, state.games_p2],
            "points": [state.points_p1, state.points_p2],
            "first_server": state.first_server,
            "best_of": state.best_of,
            "decided": state.decided,
        },
        "serve_point_probability": {"p1": round(p1_serve, 4), "p2": round(p2_serve, 4)},
        "markets": {
            "match_winner": {"p1": round(match_p, 4), "p2": round(1 - match_p, 4)},
            "set_winner": {"p1": round(set_p, 4), "p2": round(1 - set_p, 4)},
            "set_total_games": _distribution_summary(set_totals),
            "match_total_games": _distribution_summary(match_totals),
            "game_handicap": _distribution_summary(margins),
        },
    }


def forecast_from_flashscore(
    match: dict[str, Any],
    point_by_point: dict[str, Any] | None,
    pre_match_probability: float,
    *,
    best_of: int = 3,
) -> dict[str, Any]:
    """Build a live market report from Flashscore payloads and a pre-match prior."""
    state = live_state_from_flashscore(match, best_of=best_of)
    if state is None:
        raise ValueError("match has no live periods")
    p1_serve, p2_serve = serve_priors_from_match_probability(pre_match_probability, best_of=best_of)
    observations = serve_observations_from_point_by_point(
        games_from_point_by_point(point_by_point or {})
    )
    won, played = observations.get(1, (0, 0))
    if played:
        p1_serve = update_serve_probability(p1_serve, won, played)
    won, played = observations.get(2, (0, 0))
    if played:
        p2_serve = update_serve_probability(p2_serve, won, played)
    report = market_report(state, p1_serve, p2_serve)
    report["pre_match_probability"] = {"p1": round(pre_match_probability, 4)}
    report["serve_observations"] = {
        str(side): {"won": won, "played": played} for side, (won, played) in observations.items()
    }
    return report
