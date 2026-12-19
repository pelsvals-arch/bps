from __future__ import annotations

import pytest

from betdash.analytics.kelly_stake import (
    StakeResult,
    edge_pct,
    fair_odds_from_prob,
    kelly_fraction,
    stake_size,
)


# --- kelly_fraction ---
@pytest.mark.parametrize(
    "prob,odds,fraction,expected",
    [
        (0.5, 2.0, 1.0, 0.0),
        (0.55, 2.0, 1.0, 0.1),
        (0.6, 2.0, 0.25, 0.05),
        (0.7, 2.0, 1.0, 0.4),
        (0.8, 3.0, 0.25, 0.175),
    ],
)
def test_kelly_fraction_values(prob, odds, fraction, expected):
    result = kelly_fraction(prob, odds, fraction)
    assert result == pytest.approx(expected, abs=0.001)


def test_kelly_negative_edge_returns_zero():
    assert kelly_fraction(0.4, 2.0) == 0.0


def test_kelly_clamp_false_returns_negative():
    raw = kelly_fraction(0.4, 2.0, clamp=False)
    assert raw < 0


# --- fair_odds_from_prob ---
def test_fair_odds():
    assert fair_odds_from_prob(0.5) == 2.0
    assert fair_odds_from_prob(1.0 / 3) == 3.0
    assert fair_odds_from_prob(None) is None
    assert fair_odds_from_prob(0) is None
    assert fair_odds_from_prob(1.0) is None


# --- edge_pct ---
def test_edge_positive():
    # model prob=0.6 vs adjusted offered 2.0*(1-0.05)=1.9 => 14% edge
    e = edge_pct(0.6, 2.0, 0.05)
    assert e == pytest.approx(14.0)


def test_edge_negative():
    # model prob=0.45 vs adjusted offered 2.0*(1-0.05)=1.9 => -14.5% edge
    e = edge_pct(0.45, 2.0, 0.05)
    assert e == pytest.approx(-14.5)


def test_edge_none_inputs():
    assert edge_pct(None, 2.0) is None
    assert edge_pct(0.5, None) is None


# --- stake_size ---
def test_stake_full_pipeline():
    result: StakeResult = stake_size(
        bankroll=1000,
        model_prob=0.55,
        offered_odds=2.0,
        kelly_frac=0.25,
        max_fraction=0.05,
        min_stake=10,
    )
    assert result.fraction == pytest.approx(0.025)
    assert result.amount == 25.0
    assert result.edge_pct > 0
    assert result.fair_odds == pytest.approx(1 / 0.55)


def test_stake_below_minimum_returns_zero_amount():
    result: StakeResult = stake_size(bankroll=100, model_prob=0.55, offered_odds=2.0, min_stake=100)
    assert result.amount == 0.0
    assert result.fraction == 0.0


def test_stake_max_fraction_cap():
    # Kelly at p=0.7 odds=2 → full kelly=0.4; capped to 0.05 with frac 0.25
    cap_at = 0.05 * 0.25
    result: StakeResult = stake_size(
        bankroll=1000, model_prob=0.7, offered_odds=2.0, kelly_frac=0.25, max_fraction=cap_at
    )
    assert result.fraction <= cap_at + 1e-9


def test_stake_negative_edge_gives_zero_amount():
    # p=0.45 odds=2 → no edge
    result: StakeResult = stake_size(1000, 0.45, 2.0, min_stake=0)
    assert result.amount == 0.0


# --- NamedTuple structure ---
def test_result_is_namedtuple():
    r: StakeResult = stake_size(1000, 0.55, 2.0, min_stake=0)
    assert isinstance(r, StakeResult)
    for f in ("fraction", "amount", "edge_pct", "fair_odds"):
        assert hasattr(r, f)
