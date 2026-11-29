from betdash.tennis.markets import market_probabilities_for_outcomes

DIST = {
    ((6, 4), (6, 3)): 0.6,
    ((4, 6), (3, 6)): 0.3,
    ((7, 6), (6, 4)): 0.1,
}


def test_helper_renormalizes_requested_outcomes():
    got = market_probabilities_for_outcomes(DIST, "match_winner", None, {"p1", "p2"})
    assert got == {"p1": 0.7, "p2": 0.3}


def test_helper_drops_push_and_renormalizes():
    got = market_probabilities_for_outcomes(
        {
            ((6, 6), (7, 5)): 0.2,
            ((6, 4), (6, 3)): 0.5,
            ((7, 5), (7, 6)): 0.3,
        },
        "total_games",
        24.0,
        {"over", "under"},
    )
    assert set(got) == {"over", "under"}
    assert abs(sum(got.values()) - 1.0) < 1e-9


def test_helper_returns_empty_when_no_resolvable_mass():
    assert (
        market_probabilities_for_outcomes(
            {((6, 6), (7, 5)): 1.0}, "set_total", 12.0, {"over", "under"}, set_index=9
        )
        == {}
    )


def test_helper_returns_empty_for_missing_line():
    assert market_probabilities_for_outcomes(DIST, "total_games", None, {"over", "under"}) == {}
