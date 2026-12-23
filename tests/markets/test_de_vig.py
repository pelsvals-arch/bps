from __future__ import annotations

import pytest

from betdash.markets.de_vig import (
    devig_probs,
    fair_odds,
    implied_probs,
    is_sane_book,
    overround,
    power,
    proportional,
    shin,
)


def test_implied_probs_normalizes_inverse_odds():
    probs = implied_probs([2.0, 2.0])
    assert probs == pytest.approx([0.5, 0.5])


def test_implied_probs_empty_returns_empty():
    assert implied_probs([]) == []


def test_implied_probs_rejects_non_positive():
    with pytest.raises(ValueError):
        implied_probs([2.0, 0.0])


def test_implied_probs_rejects_invalid_total():
    # Infinite odds are invalid decimal odds.
    with pytest.raises(ValueError):
        implied_probs([float("inf")])


def test_implied_probs_normalizes_typical_book():
    probs = implied_probs([1.5, 3.0])
    assert sum(probs) == pytest.approx(1.0)


def test_proportional_alias_and_overround():
    odds = [1.9, 1.9]
    probs = proportional(odds)
    assert probs == pytest.approx(implied_probs(odds))
    assert overround(odds) == pytest.approx((1 / 1.9 + 1 / 1.9) - 1.0)
    assert overround([]) == 0.0


def test_fair_odds_round_trip():
    odds = [2.1, 1.8]
    fair = fair_odds(odds)
    probs = implied_probs(odds)
    assert fair == pytest.approx([1 / p for p in probs])


def test_power_devig_handles_overround_and_overbroke():
    odds = [1.9, 2.1]
    probs = power(odds)
    assert sum(probs) == pytest.approx(1.0)
    assert probs[0] > probs[1]
    # overbroke market (sum implied < 1)
    overbroke = [2.2, 2.2]
    probs2 = power(overbroke)
    assert sum(probs2) == pytest.approx(1.0)


def test_power_devig_no_margin_returns_normalized_raw():
    probs = power([2.0, 2.0])
    assert probs == pytest.approx([0.5, 0.5])


def test_shin_devig_favors_favorite_more_than_proportional():
    odds = [1.5, 3.5, 6.0]
    p_prop = proportional(odds)
    p_shin = shin(odds)
    assert sum(p_shin) == pytest.approx(1.0)
    # Shin should allocate more to favorite and less to longshot than proportional.
    assert p_shin[0] > p_prop[0]
    assert p_shin[-1] < p_prop[-1]


def test_shin_no_margin_falls_back_to_normalized():
    probs = shin([2.0, 2.0])
    assert probs == pytest.approx([0.5, 0.5])


def test_is_sane_book_accepts_plausible_markets():
    assert is_sane_book([1.9, 1.9]) is True
    assert is_sane_book([1.5, 3.0]) is True  # sum exactly 1.0
    assert is_sane_book([1.5, 3.5, 6.0]) is True  # 3-way book ~1.12


def test_is_sane_book_rejects_corrupt_or_extreme_prices():
    assert is_sane_book([2.5, 2.5]) is False  # sum 0.8: stale/mismatched sides
    assert is_sane_book([1.01, 1.01]) is False  # sum ~1.98: absurd margin
    assert is_sane_book([1.0, 2.0]) is False
    assert is_sane_book([2.0, float("nan")]) is False
    assert is_sane_book([2.0]) is False
    assert is_sane_book([]) is False


def test_devig_probs_dispatch_and_unknown_method():
    odds = [1.9, 1.9]
    assert devig_probs(odds, method="proportional") == pytest.approx(proportional(odds))
    assert devig_probs(odds, method="power") == pytest.approx(power(odds))
    assert devig_probs(odds, method="shin") == pytest.approx(shin(odds))
    with pytest.raises(ValueError):
        devig_probs(odds, method="nope")


def test_invalid_odds_rejected():
    for fn in (proportional, power, shin):
        with pytest.raises(ValueError):
            fn([1.0, 2.0])
        with pytest.raises(ValueError):
            fn([2.0, float("nan")])


def test_empty_odds_return_empty():
    assert proportional([]) == []
    assert power([]) == []
    assert shin([]) == []
    assert fair_odds([]) == []
    assert devig_probs([], method="power") == []


def test_shin_pathological_margin_falls_back_to_proportional():
    # Extremely overround market where Shin upper bound does not bracket a root.
    odds = [1.01, 1.01]
    probs = shin(odds)
    assert probs == pytest.approx(proportional(odds))
    assert sum(probs) == pytest.approx(1.0)


def test_power_handles_extreme_overround_gracefully():
    # Very extreme overround should still return a valid probability vector.
    odds = [1.01, 1.01]
    probs = power(odds)
    assert len(probs) == 2
    assert sum(probs) == pytest.approx(1.0)
    assert all(p > 0 for p in probs)


def test_power_max_iter_zero_returns_normalized_fallback():
    odds = [1.9, 2.1]
    probs = power(odds, max_iter=0)
    assert len(probs) == 2
    assert sum(probs) == pytest.approx(1.0)
    assert all(p > 0 for p in probs)
    # should remain ordered by odds-implied strength
    assert probs[0] > probs[1]


def test_shin_max_iter_zero_uses_midpoint_fallback():
    odds = [1.7, 2.2, 3.4]
    probs = shin(odds, max_iter=0)
    assert len(probs) == 3
    assert sum(probs) == pytest.approx(1.0)
    assert probs[0] > probs[1] > probs[2]
