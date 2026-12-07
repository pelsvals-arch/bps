"""Tests for the in-play tennis probability engine."""

from __future__ import annotations

import pytest

from betdash.tennis.dp import _set_distribution, exact_score_distribution
from betdash.tennis.live import (
    LiveState,
    handicap_probability,
    live_score_distribution,
    live_state_from_flashscore,
    match_total_over,
    match_win_probability,
    match_win_probability_from_point_probs,
    serve_priors_from_match_probability,
    set_total_over,
    set_win_probability,
    update_serve_probability,
)


def _mid_state(**overrides: object) -> LiveState:
    values: dict[str, object] = {
        "sets_p1": 1,
        "sets_p2": 0,
        "games_p1": 3,
        "games_p2": 2,
        "points_p1": 0,
        "points_p2": 0,
        "first_server": 1,
        "played_games_p1": 6,
        "played_games_p2": 4,
    }
    values.update(overrides)
    return LiveState(**values)  # type: ignore[arg-type]


def test_start_state_matches_exact_distribution() -> None:
    p1, p2 = 0.62, 0.58
    start = LiveState(0, 0, 0, 0, 0, 0, 1)
    live = live_score_distribution(start, p1, p2)
    exact = exact_score_distribution(p1, p2)
    assert set(live) == set(exact)
    for atom, prob in exact.items():
        assert live[atom] == pytest.approx(prob, abs=1e-9)


def test_start_state_matches_exact_distribution_best_of_five() -> None:
    p1, p2 = 0.63, 0.6
    start = LiveState(0, 0, 0, 0, 0, 0, 1, best_of=5)
    live = live_score_distribution(start, p1, p2)
    exact = exact_score_distribution(p1, p2, best_of=5)
    assert set(live) == set(exact)
    for atom, prob in exact.items():
        assert live[atom] == pytest.approx(prob, abs=1e-9)


def test_start_set_win_probability_matches_set_distribution() -> None:
    p1, p2 = 0.62, 0.58
    start = LiveState(0, 0, 0, 0, 0, 0, 1)
    dist = live_score_distribution(start, p1, p2)
    expected = sum(prob for (a, b), prob in _set_distribution(p1, p2, 1, True).items() if a > b)
    assert set_win_probability(dist) == pytest.approx(expected, abs=1e-9)


def test_decided_match_raises() -> None:
    with pytest.raises(ValueError, match="already decided"):
        live_score_distribution(LiveState(2, 0, 0, 0), 0.62, 0.62)


def test_points_in_current_game_change_probability() -> None:
    p1, p2 = 0.62, 0.62
    base = LiveState(0, 0, 0, 0, 0, 0, 1)
    ahead = LiveState(0, 0, 0, 0, 3, 0, 1)
    behind = LiveState(0, 0, 0, 0, 0, 3, 1)
    p_base = match_win_probability(base, live_score_distribution(base, p1, p2))
    p_ahead = match_win_probability(ahead, live_score_distribution(ahead, p1, p2))
    p_behind = match_win_probability(behind, live_score_distribution(behind, p1, p2))
    assert p_ahead > p_base > p_behind


def test_tiebreak_points_are_used() -> None:
    state = LiveState(0, 0, 6, 6, 3, 2, 1)
    p1, p2 = 0.65, 0.6
    dist = live_score_distribution(state, p1, p2)
    prob = match_win_probability(state, dist)
    assert 0.0 < prob < 1.0
    assert prob > 0.5
    assert sum(dist.values()) == pytest.approx(1.0)


def test_totals_and_handicap_are_consistent() -> None:
    state = _mid_state()
    dist = live_score_distribution(state, 0.62, 0.6)
    assert match_total_over(dist, -1) == pytest.approx(1.0)
    assert match_total_over(dist, 100) == pytest.approx(0.0)
    assert match_total_over(dist, 22.5) <= match_total_over(dist, 21.5)
    assert set_total_over(dist, 100) == pytest.approx(0.0)
    assert set_total_over(dist, -1) == pytest.approx(1.0)
    assert handicap_probability(state, dist, -100) == pytest.approx(1.0)
    assert handicap_probability(state, dist, 100) == pytest.approx(0.0)
    assert handicap_probability(state, dist, -0.5) >= handicap_probability(state, dist, 0.5)


def test_serve_priors_round_trip() -> None:
    p1, p2 = serve_priors_from_match_probability(0.7)
    assert p1 > p2
    assert match_win_probability_from_point_probs(p1, p2) == pytest.approx(0.7, abs=1e-4)


def test_serve_update_moves_toward_observation() -> None:
    updated = update_serve_probability(0.62, 60, 100)
    assert 0.6 < updated < 0.62
    assert update_serve_probability(0.62, 0, 0) == 0.62


def test_live_state_from_flashscore() -> None:
    match = {
        "home_score": 1,
        "away_score": 0,
        "periods": [{"home": 6, "away": 4}, {"home": 3, "away": 2}],
        "current_game": {"home_points": "30", "away_points": "15"},
    }
    state = live_state_from_flashscore(match)
    assert state is not None
    assert (state.sets_p1, state.sets_p2) == (1, 0)
    assert (state.games_p1, state.games_p2) == (3, 2)
    assert (state.points_p1, state.points_p2) == (2, 1)
    assert (state.played_games_p1, state.played_games_p2) == (6, 4)
    assert state.first_server == 1


def test_live_state_alternates_first_server_after_odd_set() -> None:
    match = {
        "home_score": 1,
        "away_score": 0,
        "periods": [{"home": 7, "away": 6}, {"home": 0, "away": 0}],
    }
    state = live_state_from_flashscore(match)
    assert state is not None
    assert state.first_server == 2


def test_live_state_tiebreak_points() -> None:
    match = {
        "home_score": 0,
        "away_score": 0,
        "periods": [{"home": 6, "away": 6}],
        "current_game": {"home_points": "3", "away_points": "2"},
    }
    state = live_state_from_flashscore(match)
    assert state is not None
    assert (state.points_p1, state.points_p2) == (3, 2)


def test_live_state_without_periods_is_none() -> None:
    assert live_state_from_flashscore({}) is None
