from __future__ import annotations

import pytest

from betdash.tennis.dp import _set_distribution, exact_score_distribution


def test_set_distribution_without_tiebreak_uses_advantage_sets() -> None:
    dist = _set_distribution(0.6, 0.6, 1, tiebreak=False)
    assert sum(dist.values()) == pytest.approx(1.0)
    # Advantage sets: someone reaches 6 with a two-game lead, no 7-6 scores.
    for a, b in dist:
        assert max(a, b) >= 6
        assert abs(a - b) >= 2


def test_exact_score_distribution_with_nan_point_probability_is_empty() -> None:
    # A NaN point probability poisons every atom weight; the guard returns no scores.
    assert exact_score_distribution(float("nan"), 0.5) == {}
