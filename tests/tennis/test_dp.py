from __future__ import annotations

import pytest

from betdash.tennis.dp import _set_distribution, exact_score_distribution


def test_exact_score_distribution_bo3_valid():
    dist = exact_score_distribution(0.62, 0.58, best_of=3, tiebreak=True)
    assert dist
    assert abs(sum(dist.values()) - 1.0) < 1e-9
    assert all(len(atom) in (2, 3) for atom in dist)
    # stronger server should win more often
    p1 = sum(
        p for atom, p in dist.items() if sum(a > b for a, b in atom) > sum(b > a for a, b in atom)
    )
    assert p1 > 0.5


def test_exact_score_distribution_bo5_valid():
    dist = exact_score_distribution(0.6, 0.6, best_of=5, tiebreak=True)
    assert dist
    assert abs(sum(dist.values()) - 1.0) < 1e-9
    assert all(3 <= len(atom) <= 5 for atom in dist)


def test_exact_score_distribution_handles_bad_input():
    # bad point prob falls back to 0.5 internally
    dist = exact_score_distribution("bad", 0.5, best_of=3, tiebreak=True)  # type: ignore[arg-type]
    assert dist
    assert abs(sum(dist.values()) - 1.0) < 1e-9


def test_next_set_first_server_follows_previous_set_game_count():
    p1, p2 = 0.7, 0.4
    dist = exact_score_distribution(p1, p2, best_of=3, tiebreak=True)
    first_set = _set_distribution(p1, p2, 1, True)
    same_server = _set_distribution(p1, p2, 1, True)
    flipped_server = _set_distribution(p1, p2, 2, True)

    # 6-4 is 10 games: the first server repeats in set two.
    assert dist[((6, 4), (6, 0))] == pytest.approx(first_set[(6, 4)] * same_server[(6, 0)])
    # 6-3 is 9 games: the other player serves first in set two.
    assert dist[((6, 3), (6, 0))] == pytest.approx(first_set[(6, 3)] * flipped_server[(6, 0)])


def _advantage_reference(p1_hold, p2_hold, first_server, cap):
    from functools import lru_cache

    game_probability = {1: p1_hold, 2: 1.0 - p2_hold}

    @lru_cache(maxsize=None)
    def finish(a, b):
        if a >= 2 and a - b >= 2:
            return {(6 + a, 6 + b): 1.0}
        if b >= 2 and b - a >= 2:
            return {(6 + a, 6 + b): 1.0}
        if a + b >= cap:
            return {}
        server = first_server if (12 + a + b) % 2 == 0 else 3 - first_server
        probability = game_probability[server]
        weights = {}
        for atom, value in finish(a + 1, b).items():
            weights[atom] = weights.get(atom, 0.0) + probability * value
        for atom, value in finish(a, b + 1).items():
            weights[atom] = weights.get(atom, 0.0) + (1.0 - probability) * value
        return weights

    weights = finish(0, 0)
    total = sum(weights.values())
    return {atom: value / total for atom, value in weights.items()} if total else {}


def test_advantage_set_alternates_serve_every_game(monkeypatch):
    from betdash.tennis import dp

    monkeypatch.setattr(dp, "_ADVANTAGE_CAP", 8)

    got = dp._advantage_set_distribution(0.7, 0.4, 1)
    expected = _advantage_reference(0.7, 0.4, 1, cap=8)

    assert got == pytest.approx(expected)


def test_advantage_set_at_one_all_uses_alternating_server(monkeypatch):
    from betdash.tennis import dp

    calls = []
    real = dp.server_after_games

    def spy(first_server, games):
        calls.append((first_server, games))
        return real(first_server, games)

    monkeypatch.setattr(dp, "_ADVANTAGE_CAP", 3)
    monkeypatch.setattr(dp, "server_after_games", spy)

    dp._advantage_set_distribution(0.7, 0.4, 1)

    # 1-1 is game 15 of the set (14 played); the server alternates (no mod-4).
    assert (1, 14) in calls
