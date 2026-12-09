import pytest

from betdash.analytics.market_metrics import (
    edge_vs_consensus,
    fair_odds,
    margin,
    median,
    movement_windows,
    z_score,
)


def test_median_odd_even():
    assert median([1, 2, 3]) == 2
    assert median([1, 2, 3, 4]) == 2.5


def test_z_score():
    z = z_score(2.2, [2.0, 2.1, 2.0, 1.9])
    assert z is not None
    assert z > 0
    assert z_score(2.0, [2.0, 2.0]) == 0.0


def test_empty_inputs_return_neutral_values():
    assert margin([]) == 0.0
    assert fair_odds([]) == []
    assert median([]) is None
    assert movement_windows([]) == {
        "1m_pct": None,
        "5m_pct": None,
        "15m_pct": None,
        "60m_pct": None,
    }


def test_margin_and_fair_odds_ignore_invalid_prices():
    assert margin([None, 1.5, 2.0]) == pytest.approx(1 / 1.5 + 0.5 - 1)
    assert margin([1.0, 1.5]) == 0.0
    assert fair_odds([2.0, 2.0]) == [2.0, 2.0]


def test_edge_vs_consensus_requires_both_prices():
    assert edge_vs_consensus(None, 2.0) is None
    assert edge_vs_consensus(2.0, None) is None
    assert edge_vs_consensus(2.0, 0.0) is None
    assert edge_vs_consensus(2.4, 2.0) == pytest.approx(0.2)


def test_z_score_requires_a_value_and_enough_history():
    assert z_score(None, [1.0, 2.0]) is None
    assert z_score(1.0, [1.0]) == 0.0


def test_fair_odds_ignores_non_finite_prices():
    assert fair_odds([float("inf")]) == []
    assert fair_odds([float("nan")]) == []
    assert fair_odds([float("inf"), float("nan"), 2.0]) == [1.0]
