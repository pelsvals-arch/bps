from __future__ import annotations

import pytest

from betdash.analytics.kelly import expected_value, kelly_fraction


@pytest.mark.parametrize(
    "win_prob,odds_decimal,fraction,expected",
    [
        # No edge -> 0
        (0.45, 2.0, 1.0, 0.0),
        # Edge exists but fraction applied: f*=(0.6*1-0.4)/1=0.2, quarter=0.05
        (0.60, 2.0, 0.25, pytest.approx(0.05)),
        # Full Kelly on even money with p=0.7
        (0.70, 2.0, 1.0, pytest.approx(0.4)),
        # High odds low probability: f*=(0.15*7-0.85)/7=0.028571..., quarter=0.0071429
        (0.15, 8.0, 0.25, pytest.approx(0.007142857, rel=0.01)),
        # Invalid prob -> 0
        (0.0, 2.0, 1.0, 0.0),
        (1.0, 2.0, 1.0, 0.0),
    ],
)
def test_kelly_fraction(win_prob, odds_decimal, fraction, expected):
    result = kelly_fraction(win_prob, odds_decimal, fraction)
    assert result == pytest.approx(expected, abs=0.001)


def test_kelly_fraction_invalid_odds_returns_zero():
    assert kelly_fraction(0.6, 1.0) == 0.0
    assert kelly_fraction(0.6, 0.5) == 0.0
    assert kelly_fraction(float("nan"), 2.0) == 0.0


def test_expected_value_positive_edge():
    ev = expected_value(0.6, 2.0, 100)
    assert ev > 0
    assert ev == pytest.approx(20.0)


def test_expected_value_negative_edge():
    ev = expected_value(0.4, 2.0, 100)
    assert ev < 0
    assert ev == pytest.approx(-20.0)
