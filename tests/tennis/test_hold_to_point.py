import pytest

from betdash.tennis.markov import game_probability_from_point, point_probability_from_hold


@pytest.mark.parametrize("hold", [0.35, 0.5, 0.62, 0.78])
def test_point_probability_inverts_hold_probability(hold):
    point = point_probability_from_hold(hold)
    assert 0.0 < point < 1.0
    assert game_probability_from_point(point) == pytest.approx(hold, abs=1e-4)
