from __future__ import annotations

import pytest

from betdash.markets.odds_math import (
    american_to_decimal,
    breakeven_probability,
    decimal_to_american,
    decimal_to_fractional,
    expected_value,
    fractional_to_decimal,
    implied_probability,
    no_vig,
    parlay_decimal,
)


@pytest.mark.parametrize(
    ("decimal", "american"),
    [(2.0, 100), (1.5, -200), (3.25, 225), (1.01, -10000)],
)
def test_american_decimal_round_trip(decimal: float, american: int) -> None:
    assert decimal_to_american(decimal) == american
    assert american_to_decimal(american) == pytest.approx(decimal)


def test_fractional_conversion() -> None:
    assert fractional_to_decimal("5/2") == pytest.approx(3.5)
    assert fractional_to_decimal((1, 2)) == pytest.approx(1.5)
    assert decimal_to_fractional(3.5) == "5/2"
    assert decimal_to_fractional(2.0) == "1/1"


def test_implied_probability_and_no_vig() -> None:
    assert implied_probability(2.0) == pytest.approx(0.5)
    assert implied_probability(4.0) == pytest.approx(0.25)
    assert no_vig([2.0, 2.0]) == pytest.approx([0.5, 0.5])
    assert no_vig([1.5, 3.0]) == pytest.approx([2 / 3, 1 / 3])


def test_expected_value_and_breakeven() -> None:
    assert expected_value(2.0, 0.6) == pytest.approx(0.2)
    assert expected_value(2.0, 0.4) == pytest.approx(-0.2)
    assert expected_value(2.0, 0.6, stake=10.0) == pytest.approx(2.0)
    assert breakeven_probability(2.5) == pytest.approx(0.4)


def test_parlay_multiplies_decimal_odds() -> None:
    assert parlay_decimal([2.0, 1.5, 3.0]) == pytest.approx(9.0)
    assert parlay_decimal([]) == pytest.approx(1.0)


@pytest.mark.parametrize("bad", [0.0, -1.0, 1.0])
def test_invalid_decimal_odds_raise(bad: float) -> None:
    with pytest.raises(ValueError):
        implied_probability(bad)


def test_invalid_american_zero_raises() -> None:
    with pytest.raises(ValueError):
        american_to_decimal(0)


def test_invalid_fractional_raises() -> None:
    with pytest.raises(ValueError):
        fractional_to_decimal("bad")
    with pytest.raises(ValueError):
        fractional_to_decimal("1/0")


def test_no_vig_of_empty_odds_is_empty() -> None:
    assert no_vig([]) == []


def test_fractional_with_non_numeric_parts_raises() -> None:
    with pytest.raises(ValueError, match="look like"):
        fractional_to_decimal("x/2")


def test_expected_value_rejects_probability_outside_unit_interval() -> None:
    with pytest.raises(ValueError, match="between 0 and 1"):
        expected_value(2.0, 1.5)
