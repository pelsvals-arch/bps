"""In-play tennis probabilities from a live score state.

The pre-match model is a prior.  Once the match starts the score itself is
evidence: this module conditions the remaining match on the current
sets/games/points and on point-level serve probabilities, producing one exact
distribution that prices all five live markets used by the project:

- match winner
- set winner (current set)
- game handicap (full match, half-integer line)
- set total games
- match total games

The math reuses the set distribution from :mod:`betdash.tennis.dp`.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from .dp import (
    _advantage_set_distribution,
    _clip_point,
    _set_distribution,
    _tiebreak_win_probability,
    exact_score_distribution,
)
from .markov import game_probability_from_point, server_after_games

ScoreAtom = tuple[tuple[int, int], ...]
SetDistribution = dict[tuple[int, int], float]

_POINT_LABELS = {"0": 0, "15": 1, "30": 2, "40": 3, "AD": 4, "A": 4}


@dataclass(frozen=True)
class LiveState:
    """Score of a tennis match at one instant (best of 3 or 5)."""

    sets_p1: int
    sets_p2: int
    games_p1: int
    games_p2: int
    points_p1: int = 0
    points_p2: int = 0
    first_server: int = 1
    best_of: int = 3
    tiebreak: bool = True
    played_games_p1: int = 0
    played_games_p2: int = 0

    @property
    def wins_needed(self) -> int:
        return 3 if self.best_of == 5 else 2

    @property
    def decided(self) -> bool:
        return self.sets_p1 >= self.wins_needed or self.sets_p2 >= self.wins_needed


def _period_score(period: dict[str, Any]) -> tuple[int, int]:
    return int(period.get("home") or 0), int(period.get("away") or 0)


def _point_count(value: Any, *, tiebreak: bool) -> int:
    text = str(value or "").strip().upper()
    if not text:
        return 0
    if tiebreak:
        try:
            return max(0, int(text))
        except ValueError:
            return 0
    return _POINT_LABELS.get(text, 0)


def live_state_from_flashscore(
    match: dict[str, Any], *, best_of: int = 3, tiebreak: bool = True
) -> LiveState | None:
    """Build a :class:`LiveState` from a Flashscore match payload.

    ``periods`` is the list of set scores (the last one is the current set),
    ``home_score``/``away_score`` are sets won and ``current_game`` carries
    the points of the game in progress.
    """
    periods = match.get("periods") or []
    if not periods:
        return None
    sets_p1 = int(match.get("home_score") or 0)
    sets_p2 = int(match.get("away_score") or 0)
    first_server = 1
    played_p1 = played_p2 = 0
    for period in periods[:-1]:
        games_a, games_b = _period_score(period)
        played_p1 += games_a
        played_p2 += games_b
        first_server = server_after_games(first_server, games_a + games_b)
    games_p1, games_p2 = _period_score(periods[-1])
    in_tiebreak = tiebreak and games_p1 == 6 and games_p2 == 6
    current = match.get("current_game") or {}
    return LiveState(
        sets_p1=sets_p1,
        sets_p2=sets_p2,
        games_p1=games_p1,
        games_p2=games_p2,
        points_p1=_point_count(current.get("home_points"), tiebreak=in_tiebreak),
        points_p2=_point_count(current.get("away_points"), tiebreak=in_tiebreak),
        first_server=first_server,
        best_of=best_of,
        tiebreak=tiebreak,
        played_games_p1=played_p1,
        played_games_p2=played_p2,
    )


@lru_cache(maxsize=None)
def _game_from_points(server_point: float, won: int, lost: int) -> float:
    """Probability the server wins the game from ``won``-``lost`` points."""
    if won >= 4 and won - lost >= 2:
        return 1.0
    if lost >= 4 and lost - won >= 2:
        return 0.0
    if won >= 3 and lost >= 3:
        deuce = (
            server_point
            * server_point
            / (server_point * server_point + (1 - server_point) * (1 - server_point))
        )
        if won == lost:
            return deuce
        if won == lost + 1:
            return server_point + (1 - server_point) * deuce
        return (1 - server_point) * deuce
    return server_point * _game_from_points(server_point, won + 1, lost) + (
        1 - server_point
    ) * _game_from_points(server_point, won, lost + 1)


def _tiebreak_server(first_server: int, point_index: int) -> int:
    """Server of the ``point_index``-th point (0-based) in a tiebreak."""
    if point_index == 0:
        return first_server
    pair = (point_index - 1) // 2
    return first_server if pair % 2 == 1 else 3 - first_server


@lru_cache(maxsize=None)
def _tiebreak_from_points(
    p1_point: float, p2_point: float, won1: int, won2: int, first_server: int
) -> float:
    """Probability player 1 wins the tiebreak from ``won1``-``won2``."""
    if won1 >= 7 and won1 - won2 >= 2:
        return 1.0
    if won2 >= 7 and won2 - won1 >= 2:
        return 0.0
    if won1 == won2 and won1 >= 6:
        return _tiebreak_deuce(p1_point, p2_point, first_server, won1 + won2)
    server = _tiebreak_server(first_server, won1 + won2)
    p1_point_win = p1_point if server == 1 else 1 - p2_point
    return p1_point_win * _tiebreak_from_points(
        p1_point, p2_point, won1 + 1, won2, first_server
    ) + (1 - p1_point_win) * _tiebreak_from_points(p1_point, p2_point, won1, won2 + 1, first_server)


def _tiebreak_deuce(p1_point: float, p2_point: float, first_server: int, played: int) -> float:
    """Probability player 1 wins a tiebreak tied at 6-6 or later.

    After a tiebreak reaches 6-6, two points are served by the same player
    and the pair server alternates, so the win-by-two phase is a two-state
    Markov chain that can be solved in closed form.
    """
    server = _tiebreak_server(first_server, played)
    if server == 1:
        x = p1_point * p1_point
        split = 2 * p1_point * (1 - p1_point)
        y = (1 - p2_point) * (1 - p2_point)
        split_other = 2 * p2_point * (1 - p2_point)
    else:
        x = (1 - p2_point) * (1 - p2_point)
        split = 2 * p2_point * (1 - p2_point)
        y = p1_point * p1_point
        split_other = 2 * p1_point * (1 - p1_point)
    return (x + split * y) / (1 - split * split_other)


def set_distribution_from_state(
    state: LiveState, p1_point: float, p2_point: float, *, tiebreak: bool | None = None
) -> SetDistribution:
    """Exact distribution of the current set's final games score."""
    tiebreak = state.tiebreak if tiebreak is None else tiebreak
    p1 = _clip_point(p1_point)
    p2 = _clip_point(p2_point)
    first = state.first_server
    a0, b0 = state.games_p1, state.games_p2
    hold1 = game_probability_from_point(p1)
    hold2 = game_probability_from_point(p2)

    @lru_cache(maxsize=None)
    def finish(a: int, b: int) -> tuple[tuple[tuple[int, int], float], ...]:
        if a >= 6 and a - b >= 2:
            return (((a, b), 1.0),)
        if b >= 6 and b - a >= 2:
            return (((a, b), 1.0),)
        if a == 6 and b == 6:
            if tiebreak:
                if (a, b) == (a0, b0) and state.points_p1 + state.points_p2 > 0:
                    prob = _tiebreak_from_points(p1, p2, state.points_p1, state.points_p2, first)
                else:
                    prob = _tiebreak_win_probability(p1, p2, first)
                return (((7, 6), prob), ((6, 7), 1 - prob))
            dist = _advantage_set_distribution(hold1, hold2, first)
            return tuple(sorted(dist.items()))
        server = server_after_games(first, a + b)
        if (a, b) == (a0, b0) and state.points_p1 + state.points_p2 > 0:
            server_point = p1 if server == 1 else p2
            game_win = _game_from_points(server_point, state.points_p1, state.points_p2)
        else:
            game_win = hold1 if server == 1 else hold2
        p1_game = game_win if server == 1 else 1 - game_win
        result: dict[tuple[int, int], float] = {}
        for (na, nb), prob in finish(a + 1, b):
            result[(na, nb)] = result.get((na, nb), 0.0) + p1_game * prob
        for (na, nb), prob in finish(a, b + 1):
            result[(na, nb)] = result.get((na, nb), 0.0) + (1 - p1_game) * prob
        return tuple(sorted(result.items()))

    return dict(finish(a0, b0))


def live_score_distribution(
    state: LiveState, p1_point: float, p2_point: float
) -> dict[ScoreAtom, float]:
    """Distribution of the remaining set scores (current set first).

    The first atom element is the final score of the current set (including
    games already played); later elements are the remaining sets.  Raises
    ``ValueError`` when the match is already decided.
    """
    if state.decided:
        raise ValueError("match already decided")
    p1 = _clip_point(p1_point)
    p2 = _clip_point(p2_point)
    need = state.wins_needed
    current = set_distribution_from_state(state, p1, p2)

    @lru_cache(maxsize=None)
    def rest(sets_a: int, sets_b: int, first: int) -> tuple[tuple[ScoreAtom, float], ...]:
        if sets_a >= need or sets_b >= need:
            return (((), 1.0),)
        out: dict[ScoreAtom, float] = {}
        for (a, b), prob in _set_distribution(p1, p2, first, state.tiebreak).items():
            next_first = server_after_games(first, a + b)
            won_a = 1 if a > b else 0
            won_b = 1 if b > a else 0
            for suffix, suffix_prob in rest(sets_a + won_a, sets_b + won_b, next_first):
                atom = ((a, b),) + suffix
                out[atom] = out.get(atom, 0.0) + prob * suffix_prob
        return tuple(sorted(out.items()))

    result: dict[ScoreAtom, float] = {}
    for (a, b), prob in current.items():
        next_first = server_after_games(state.first_server, a + b)
        won_a = 1 if a > b else 0
        won_b = 1 if b > a else 0
        for suffix, suffix_prob in rest(state.sets_p1 + won_a, state.sets_p2 + won_b, next_first):
            atom = ((a, b),) + suffix
            result[atom] = result.get(atom, 0.0) + prob * suffix_prob
    total = sum(result.values())
    return {atom: prob / total for atom, prob in result.items()} if total else {}


def _sets_won(state: LiveState, atom: ScoreAtom) -> tuple[int, int]:
    p1 = state.sets_p1 + sum(1 for a, b in atom if a > b)
    p2 = state.sets_p2 + sum(1 for a, b in atom if b > a)
    return p1, p2


def match_win_probability(state: LiveState, dist: dict[ScoreAtom, float]) -> float:
    return sum(
        prob for atom, prob in dist.items() if (lambda s: s[0] > s[1])(_sets_won(state, atom))
    )


def set_win_probability(dist: dict[ScoreAtom, float]) -> float:
    return sum(prob for atom, prob in dist.items() if atom and atom[0][0] > atom[0][1])


def set_total_over(dist: dict[ScoreAtom, float], line: float) -> float:
    return sum(prob for atom, prob in dist.items() if atom and atom[0][0] + atom[0][1] > line)


def match_total_over(dist: dict[ScoreAtom, float], line: float) -> float:
    return sum(prob for atom, prob in dist.items() if sum(a + b for a, b in atom) > line)


def handicap_margin(state: LiveState, atom: ScoreAtom) -> int:
    """Full-match game margin for player 1 (completed sets + remaining sets)."""
    return state.played_games_p1 - state.played_games_p2 + sum(a - b for a, b in atom)


def handicap_probability(state: LiveState, dist: dict[ScoreAtom, float], line: float) -> float:
    return sum(prob for atom, prob in dist.items() if handicap_margin(state, atom) > line)


def match_win_probability_from_point_probs(
    p1_point: float, p2_point: float, *, best_of: int = 3, tiebreak: bool = True
) -> float:
    dist = exact_score_distribution(p1_point, p2_point, best_of=best_of, tiebreak=tiebreak)
    return sum(
        prob
        for atom, prob in dist.items()
        if sum(1 for a, b in atom if a > b) > sum(1 for a, b in atom if b > a)
    )


def serve_priors_from_match_probability(
    target: float, *, base: float = 0.62, best_of: int = 3
) -> tuple[float, float]:
    """Split a pre-match win probability into symmetric serve priors.

    Both players' point-on-serve probabilities move away from ``base`` by the
    same amount so that the exact match probability matches ``target``.
    """
    target = min(0.99, max(0.01, float(target)))
    low, high = -0.25, 0.25
    for _ in range(40):
        middle = (low + high) / 2
        prob = match_win_probability_from_point_probs(base + middle, base - middle, best_of=best_of)
        if prob < target:
            low = middle
        else:
            high = middle
    middle = (low + high) / 2
    return _clip_point(base + middle), _clip_point(base - middle)


def update_serve_probability(
    prior: float, points_won: int, points_played: int, *, prior_points: float = 20.0
) -> float:
    """Beta-binomial update of a serve probability with observed points."""
    if points_played <= 0:
        return prior
    alpha = prior * prior_points + points_won
    beta = (1 - prior) * prior_points + (points_played - points_won)
    return alpha / (alpha + beta)
