from betdash.models.trainer import real_market_blend_pairs, stake_probability


def test_real_market_blend_pairs_filters_missing_probabilities():
    rows = [
        (0.6, 1, {"market_p1": 0.55}),
        (0.7, 0, {"market_p1": 0.0}),
        (0.8, 1, {"market_p1": None}),
        (0.9, 1, {"market_p1": float("nan")}),
    ]
    assert real_market_blend_pairs(rows) == [(0.6, 0.55, 1)]


def test_stake_probability_uses_model_probability():
    assert stake_probability(0.62, 0.5) == 0.62
    assert stake_probability(0.62, 0.0) == 0.62
    assert stake_probability(0.62, None) == 0.62
