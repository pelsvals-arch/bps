from __future__ import annotations

import pytest

from betdash.analytics.bankroll import BankrollTracker


def test_initial_balance():
    bt = BankrollTracker(1000)
    assert bt.balance == 1000.0
    assert bt.total_bets == 0


def test_win_increases_balance():
    bt = BankrollTracker(1000)
    bt.bet(100, 2.0, won=True)  # profit = 100*(1.0) = +100
    assert bt.balance == 1100.0
    assert bt.total_bets == 1


def test_loss_decreases_balance():
    bt = BankrollTracker(1000)
    bt.bet(100, 2.0, won=False)  # lose stake
    assert bt.balance == 900.0


def test_multiple_bets_roi():
    bt = BankrollTracker(1000)
    bt.bet(50, 2.0, True)  # win: +50
    bt.bet(50, 2.0, True)  # win: +50
    bt.bet(50, 2.0, False)  # loss: -50
    bt.bet(50, 2.0, False)  # loss: -50
    # net = 0 → balance unchanged
    assert bt.balance == 1000.0
    assert bt.roi == pytest.approx(0.0)
    assert bt.win_rate == pytest.approx(50.0)


def test_win_rate_all_wins():
    bt = BankrollTracker(1000)
    for _ in range(3):
        bt.bet(50, 2.0, True)
    assert bt.win_rate == pytest.approx(100.0)


def test_no_bets_returns_none():
    bt = BankrollTracker(1000)
    assert bt.roi is None
    assert bt.win_rate is None


def test_invalid_stake_raises():
    bt = BankrollTracker(1000)
    with pytest.raises(ValueError):
        bt.bet(0, 2.0, True)


def test_invalid_odds_raises():
    bt = BankrollTracker(1000)
    with pytest.raises(ValueError):
        bt.bet(100, 0.9, True)
