from __future__ import annotations

import pytest

from betdash.tennis.live import (
    LiveState,
    _game_from_points,
    _point_count,
    _tiebreak_deuce,
    _tiebreak_server,
    set_distribution_from_state,
)


def test_point_count_handles_numeric_tiebreak_points_and_labels() -> None:
    assert _point_count("bad", tiebreak=True) == 0
    assert _point_count("-3", tiebreak=True) == 0
    assert _point_count("7", tiebreak=True) == 7
    assert _point_count("30", tiebreak=False) == 2
    assert _point_count("weird", tiebreak=False) == 0


def test_game_from_points_resolves_deuce_and_advantage() -> None:
    serve = 0.6
    deuce = serve * serve / (serve * serve + (1 - serve) * (1 - serve))
    assert _game_from_points(serve, 4, 4) == pytest.approx(deuce)
    assert _game_from_points(serve, 4, 3) == pytest.approx(serve + (1 - serve) * deuce)
    assert _game_from_points(serve, 3, 4) == pytest.approx((1 - serve) * deuce)
    assert _game_from_points(serve, 5, 3) == pytest.approx(1.0)
    assert _game_from_points(serve, 3, 5) == pytest.approx(0.0)


def test_tiebreak_server_starts_with_first_server() -> None:
    assert _tiebreak_server(1, 0) == 1
    assert _tiebreak_server(2, 0) == 2
    assert _tiebreak_server(1, 1) == 2
    assert _tiebreak_server(1, 2) == 2
    assert _tiebreak_server(1, 3) == 1


def test_tiebreak_deuce_covers_both_server_parities() -> None:
    first = _tiebreak_deuce(0.6, 0.6, first_server=1, played=6)
    second = _tiebreak_deuce(0.6, 0.6, first_server=2, played=6)
    assert 0.0 < first < 1.0
    assert 0.0 < second < 1.0
    assert first + second == pytest.approx(1.0)


def test_set_distribution_without_tiebreak_uses_advantage_sets() -> None:
    state = LiveState(
        sets_p1=0,
        sets_p2=0,
        games_p1=6,
        games_p2=6,
        first_server=1,
        tiebreak=False,
    )
    dist = set_distribution_from_state(state, 0.6, 0.6, tiebreak=False)
    assert sum(dist.values()) == pytest.approx(1.0)
    # Advantage sets: someone reaches 6 with a two-game lead, no 7-6 scores.
    for a, b in dist:
        assert max(a, b) >= 6
        assert abs(a - b) >= 2
