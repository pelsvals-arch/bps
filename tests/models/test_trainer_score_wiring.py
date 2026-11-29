from betdash.models.trainer import Trainer

t = object.__new__(Trainer)

DIST = {
    ((6, 4), (6, 3)): 0.6,
    ((4, 6), (3, 6)): 0.3,
    ((7, 6), (6, 4)): 0.1,
}


def test_market_probs_uses_score_distribution_for_total():
    got = t._market_probs(
        "total_points",
        21.5,
        {"over": (0.5, None), "under": (0.5, None)},
        0.6,
        None,
        alpha=0.0,
        score_distribution=DIST,
    )
    assert set(got) == {"over", "under"}
    assert got["under"] > got["over"]


def test_market_probs_blends_score_with_market_when_alpha_is_positive():
    market_only = t._market_probs(
        "spread",
        1.5,
        {"p1": (2.0, None), "p2": (8.0, None)},
        0.6,
        None,
        alpha=1.0,
    )
    blended = t._market_probs(
        "spread",
        1.5,
        {"p1": (2.0, None), "p2": (8.0, None)},
        0.6,
        None,
        alpha=0.5,
        score_distribution=DIST,
    )
    assert blended["p1"] < market_only["p1"]


def test_market_probs_uses_score_probs_when_market_is_incomplete():
    got = t._market_probs(
        "game_handicap",
        1.5,
        {"p1": (2.0, None)},
        0.6,
        None,
        alpha=1.0,
        score_distribution=DIST,
    )
    assert set(got) == {"p1", "p2"}


def test_market_probs_falls_back_without_score_distribution():
    got = t._market_probs(
        "game_handicap",
        1.5,
        {"p1": (2.0, None), "p2": (2.0, None)},
        0.6,
        None,
    )
    assert set(got) == {"p1", "p2"}
    assert abs(sum(got.values()) - 1.0) < 1e-9


def test_match_winner_ignores_score_distribution():
    base = t._market_probs("match_winner", None, {}, 0.65, None)
    with_dist = t._market_probs("match_winner", None, {}, 0.65, None, score_distribution=DIST)
    assert with_dist == base


def test_market_probs_falls_back_when_line_is_missing():
    got = t._market_probs(
        "total_games",
        None,
        {"over": (2.0, None), "under": (2.0, None)},
        0.6,
        None,
        score_distribution=DIST,
    )
    assert set(got) == {"over", "under"}
    assert abs(sum(got.values()) - 1.0) < 1e-9


def test_market_probs_prices_set_game_handicap():
    got = t._market_probs(
        "set_game_handicap",
        1.5,
        {},
        0.6,
        None,
        score_distribution=DIST,
    )
    assert set(got) == {"p1", "p2"}
    assert abs(sum(got.values()) - 1.0) < 1e-9
