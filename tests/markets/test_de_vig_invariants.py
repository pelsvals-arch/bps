from __future__ import annotations

import random

import pytest

from betdash.markets.de_vig import devig_probs, fair_odds, overround, proportional


@pytest.mark.parametrize("method", ["proportional", "power", "shin"])
def test_devig_invariants_random_two_way_books(method: str) -> None:
    rng = random.Random(42)
    for _ in range(200):
        a = rng.uniform(1.01, 15.0)
        b = rng.uniform(1.01, 15.0)
        odds = [a, b]
        probs = devig_probs(odds, method=method)
        assert len(probs) == 2
        assert sum(probs) == pytest.approx(1.0)
        assert all(0.0 < p < 1.0 for p in probs)
        # lower odds => higher implied probability
        if odds[0] < odds[1]:
            assert probs[0] > probs[1]
        elif odds[0] > odds[1]:
            assert probs[0] < probs[1]
        fair = fair_odds(odds, method=method)
        assert fair == pytest.approx([1 / p for p in probs])


@pytest.mark.parametrize("method", ["proportional", "power", "shin"])
def test_devig_invariants_random_three_way_books(method: str) -> None:
    rng = random.Random(7)
    for _ in range(150):
        odds = [rng.uniform(1.2, 20.0) for _ in range(3)]
        probs = devig_probs(odds, method=method)
        assert len(probs) == 3
        assert sum(probs) == pytest.approx(1.0)
        assert all(0.0 < p < 1.0 for p in probs)
        fair = fair_odds(odds, method=method)
        assert fair[0] * probs[0] == pytest.approx(1.0)


def test_overround_sign_matches_market() -> None:
    assert overround([2.0, 2.0]) == pytest.approx(0.0)
    assert overround([1.9, 1.9]) > 0
    assert overround([2.1, 2.1]) < 0


def test_proportional_preserves_order() -> None:
    probs = proportional([1.5, 2.5, 4.0])
    assert probs[0] > probs[1] > probs[2]
