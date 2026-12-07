"""Exact dynamic-programming score distributions for tennis matches."""

from __future__ import annotations

from functools import lru_cache

from betdash.tennis.markets import ScoreAtom
from betdash.tennis.markov import game_probability_from_point, server_after_games

_EPSILON = 1e-12
_ADVANTAGE_CAP = 24


def _clip_point(value: float) -> float:
    try:
        point = float(value)
    except (TypeError, ValueError):
        return 0.5
    return min(max(point, _EPSILON), 1.0 - _EPSILON)


def _server(first_server: int, point_index: int) -> int:
    return first_server if point_index % 4 in (0, 3) else 3 - first_server


def _tiebreak_win_probability(
    p1_point: float,
    p2_point: float,
    first_server: int,
    target: int = 7,
) -> float:
    """Return the exact probability that player one wins a tiebreak."""
    p1 = _clip_point(p1_point)
    p2 = _clip_point(p2_point)
    point_probability = {1: p1, 2: 1.0 - p2}

    @lru_cache(maxsize=None)
    def win(a: int, b: int) -> float:
        if a >= target and a - b >= 2:
            return 1.0
        if b >= target and b - a >= 2:
            return 0.0
        if target - 1 <= a == b:
            # From deuce the next two points are served by one player each.
            both = p1 * (1.0 - p2)
            split = p1 * p2 + (1.0 - p1) * (1.0 - p2)
            return both / (1.0 - split) if split < 1.0 else 0.5
        server = _server(first_server, a + b)
        probability = point_probability[server]
        return probability * win(a + 1, b) + (1.0 - probability) * win(a, b + 1)

    return win(0, 0)


def _advantage_set_distribution(
    p1_hold: float,
    p2_hold: float,
    first_server: int,
) -> dict[tuple[int, int], float]:
    """Return the distribution of a set continued from 6-6 without a tiebreak."""
    game_probability = {1: p1_hold, 2: 1.0 - p2_hold}

    @lru_cache(maxsize=None)
    def finish(a: int, b: int) -> tuple[tuple[tuple[int, int], float], ...]:
        if a >= 2 and a - b >= 2:
            return (((6 + a, 6 + b), 1.0),)
        if b >= 2 and b - a >= 2:
            return (((6 + a, 6 + b), 1.0),)
        if a + b >= _ADVANTAGE_CAP:
            return ()
        # Games alternate serve after 6-6 (the tiebreak mod-4 rotation does not apply).
        server = server_after_games(first_server, 12 + a + b)
        probability = game_probability[server]
        weights: dict[tuple[int, int], float] = {}
        for atom, value in finish(a + 1, b):
            weights[atom] = weights.get(atom, 0.0) + probability * value
        for atom, value in finish(a, b + 1):
            weights[atom] = weights.get(atom, 0.0) + (1.0 - probability) * value
        return tuple(weights.items())

    weights = dict(finish(0, 0))
    total = sum(weights.values())
    return {atom: value / total for atom, value in weights.items()} if total > 0 else {}


def _set_distribution(
    p1_point: float,
    p2_point: float,
    first_server: int,
    tiebreak: bool,
) -> dict[tuple[int, int], float]:
    p1 = _clip_point(p1_point)
    p2 = _clip_point(p2_point)
    p1_hold = game_probability_from_point(p1)
    p2_hold = game_probability_from_point(p2)
    game_probability = {1: p1_hold, 2: 1.0 - p2_hold}

    @lru_cache(maxsize=None)
    def finish(a: int, b: int) -> tuple[tuple[tuple[int, int], float], ...]:
        if a >= 6 and a - b >= 2:
            return (((a, b), 1.0),)
        if b >= 6 and b - a >= 2:
            return (((a, b), 1.0),)
        if a == 6 and b == 6:
            if tiebreak:
                probability = _tiebreak_win_probability(p1, p2, first_server)
                return (((7, 6), probability), ((6, 7), 1.0 - probability))
            return tuple(_advantage_set_distribution(p1_hold, p2_hold, first_server).items())
        server = server_after_games(first_server, a + b)
        probability = game_probability[server]
        weights: dict[tuple[int, int], float] = {}
        for atom, value in finish(a + 1, b):
            weights[atom] = weights.get(atom, 0.0) + probability * value
        for atom, value in finish(a, b + 1):
            weights[atom] = weights.get(atom, 0.0) + (1.0 - probability) * value
        return tuple(weights.items())

    weights = dict(finish(0, 0))
    total = sum(weights.values())
    return {atom: value / total for atom, value in weights.items()} if total > 0 else {}


def exact_score_distribution(
    p1_point_prob: float,
    p2_point_prob: float,
    best_of: int = 3,
    tiebreak: bool = True,
) -> dict[ScoreAtom, float]:
    """Return the exact joint distribution of set scores under IID points."""
    wins_needed = 3 if int(best_of) == 5 else 2
    first_server_sets = (
        _set_distribution(p1_point_prob, p2_point_prob, 1, tiebreak),
        _set_distribution(p1_point_prob, p2_point_prob, 2, tiebreak),
    )

    @lru_cache(maxsize=None)
    def match(
        sets_a: int,
        sets_b: int,
        first_server: int,
    ) -> tuple[tuple[ScoreAtom, float], ...]:
        if sets_a >= wins_needed or sets_b >= wins_needed:
            return (((), 1.0),)
        weights: dict[ScoreAtom, float] = {}
        for set_atom, set_probability in first_server_sets[first_server - 1].items():
            a, b = set_atom
            # The first server repeats when the set had an even number of games.
            next_server = server_after_games(first_server, a + b)
            for suffix, suffix_probability in match(
                sets_a + (1 if a > b else 0),
                sets_b + (1 if b > a else 0),
                next_server,
            ):
                atom: ScoreAtom = (set_atom,) + suffix
                weights[atom] = weights.get(atom, 0.0) + set_probability * suffix_probability
        return tuple(weights.items())

    distribution = dict(match(0, 0, 1))
    total = sum(distribution.values())
    if total <= 0:
        return {}
    return {atom: value / total for atom, value in distribution.items()}
