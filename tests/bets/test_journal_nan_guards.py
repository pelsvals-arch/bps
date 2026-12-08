from __future__ import annotations

import math

import pytest

from betdash.bets.journal import BetJournal
from betdash.db.repository import Repository


def _journal(tmp_path) -> BetJournal:
    return BetJournal(Repository(str(tmp_path / "nan.sqlite")))


def test_recommend_rejects_non_finite_bankroll(tmp_path) -> None:
    recommendation = _journal(tmp_path).recommend(
        model_prob=0.6,
        odds_decimal=2.0,
        market_prob=0.5,
        bankroll=float("nan"),
    )

    assert recommendation.accepted is False
    assert "no_bankroll" in recommendation.reasons
    assert recommendation.stake == 0.0
    assert math.isfinite(recommendation.kelly_stake)


def test_place_rejects_non_finite_stake(tmp_path) -> None:
    journal = _journal(tmp_path)
    with pytest.raises(ValueError, match="finite"):
        journal.place("pred", float("nan"), 2.0, risk_override=True)


def test_place_rejects_non_finite_odds(tmp_path) -> None:
    journal = _journal(tmp_path)
    with pytest.raises(ValueError, match="finite"):
        journal.place("pred", 10.0, float("nan"), risk_override=True)
