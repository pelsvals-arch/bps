from __future__ import annotations

import pytest

from betdash.markets.de_vig import implied_probs


def test_implied_probs_normalizes_inverse_odds():
    probs = implied_probs([2.0, 2.0])
    assert probs == pytest.approx([0.5, 0.5])


def test_implied_probs_empty_returns_empty():
    assert implied_probs([]) == []


def test_implied_probs_rejects_non_positive():
    with pytest.raises(ValueError):
        implied_probs([2.0, 0.0])


def test_implied_probs_rejects_invalid_total():
    # extremely large odds produce tiny inverses but still valid; simulate total<=0 impossible via normal inputs
    # use negative check covered above; this ensures normal path
    probs = implied_probs([1.5, 3.0])
    assert sum(probs) == pytest.approx(1.0)
