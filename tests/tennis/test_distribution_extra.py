from __future__ import annotations

import pytest

from betdash.tennis.distribution import (
    _as_float,
    _as_int,
    _atom_winner,
    _time_value,
    condition_distribution_on_win_prob,
    empirical_score_distribution,
)


def test_scalar_helpers_return_none_for_invalid_values() -> None:
    assert _as_int("not-a-number") is None
    assert _as_int(None) is None
    assert _as_float("not-a-number") is None
    assert _as_float(None) is None


def test_time_value_accepts_iso_and_date_only_and_ignores_garbage() -> None:
    assert _time_value("2026-12-07T10:00:00Z") is not None
    assert _time_value("20261207") is not None
    assert _time_value("garbage") is None
    assert _time_value("") is None


def test_atom_winner_returns_none_for_tied_sets() -> None:
    assert _atom_winner(((6, 4), (6, 3))) == "p1"
    assert _atom_winner(((4, 6), (3, 6))) == "p2"
    assert _atom_winner(((7, 6), (6, 7))) is None


def test_empirical_distribution_uses_best_of_five_base_atoms() -> None:
    dist = empirical_score_distribution([], {"best_of": 5, "elo_gap": 0})
    assert len(dist) == 3
    assert all(len(atom) == 3 for atom in dist)
    assert sum(dist.values()) == pytest.approx(1.0)


def test_empirical_distribution_uses_best_of_three_base_atoms_by_default() -> None:
    dist = empirical_score_distribution([], {"best_of": 3, "elo_gap": 0})
    assert len(dist) == 3
    assert all(len(atom) == 2 for atom in dist)
    assert sum(dist.values()) == pytest.approx(1.0)


def test_empirical_distribution_skips_rows_with_other_context_retirements_and_partial_scores() -> (
    None
):
    base = {
        "surface": "clay",
        "tourney_level": "A",
        "round": "R32",
        "best_of": 3,
        "elo_gap": 80,
    }
    target = dict(base)
    history = [
        {**base, "score_p1_first": "6-4 6-3", "surface": "grass"},
        {**base, "score_p1_first": "6-4 6-3", "is_retirement": True},
        {**base, "score_p1_first": "6-4 3-2"},
        {**base, "score_p1_first": "6-4 6-7 10-8"},
    ]

    dist = empirical_score_distribution(history, target, prior_strength=0.0)

    # Nothing usable: falls back to the smoothed base atoms.
    assert len(dist) == 3
    assert sum(dist.values()) == pytest.approx(1.0)


def test_empirical_distribution_skips_unusable_context_and_scores() -> None:
    target = {
        "surface": "clay",
        "tourney_level": "A",
        "round": "R32",
        "best_of": 3,
        "elo_gap": 80,
        "observed_at": "2026-12-07T00:00:00Z",
    }
    history = [
        {
            "score_p1_first": "6-4 6-3",
            "surface": "clay",
            "tourney_level": "A",
            "round": "R32",
            "best_of": "bad",
            "elo_gap": 80,
            "observed_at": "2026-12-06T00:00:00Z",
        },
        {
            "score_p1_first": "6-4 6-3",
            "surface": "clay",
            "tourney_level": "A",
            "round": "R32",
            "best_of": 3,
            "observed_at": "2026-12-06T00:00:00Z",
        },
        {
            "score_p1_first": "not-a-score",
            "surface": "clay",
            "tourney_level": "A",
            "round": "R32",
            "best_of": 3,
            "elo_gap": 80,
            "observed_at": "20261206",
        },
        {
            "score_p1_first": "6-4 6-3",
            "surface": "clay",
            "tourney_level": "A",
            "round": "R32",
            "best_of": 3,
            "elo_gap": 80,
            "observed_at": "garbage",
        },
    ]

    dist = empirical_score_distribution(history, target, prior_strength=0.0)

    assert dist == {((6, 4), (6, 3)): 1.0}
    assert all(len(atom) == 2 for atom in dist)


def test_condition_distribution_handles_empty_and_single_winner_distributions() -> None:
    assert condition_distribution_on_win_prob({}, 0.5) == {}

    only_p1 = {((6, 4), (6, 3)): 0.25, ((6, 4), (6, 2)): 0.75}
    shifted = condition_distribution_on_win_prob(only_p1, 0.8)
    assert sum(shifted.values()) == pytest.approx(1.0)
    assert set(shifted) == set(only_p1)

    tied = {((7, 6), (6, 7)): 1.0}
    assert condition_distribution_on_win_prob(tied, 0.3) == tied
