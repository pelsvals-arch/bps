from betdash.tennis.markov import markov_score_distribution, server_after_games


def _p1_winner_prob(distribution):
    return sum(
        probability
        for atom, probability in distribution.items()
        if sum(left > right for left, right in atom) > sum(left < right for left, right in atom)
    )


def test_asymmetric_hold_rates_change_winner_probability():
    strong = markov_score_distribution(0.78, 0.52, simulations=3000, seed=11)
    weak = markov_score_distribution(0.52, 0.78, simulations=3000, seed=11)

    assert _p1_winner_prob(strong) > 0.85
    assert _p1_winner_prob(weak) < 0.15


def test_tiebreak_flag_changes_score_distribution():
    with_tiebreak = markov_score_distribution(0.56, 0.54, simulations=3000, seed=5, tiebreak=True)
    without_tiebreak = markov_score_distribution(
        0.56, 0.54, simulations=3000, seed=5, tiebreak=False
    )

    assert with_tiebreak != without_tiebreak


def test_server_after_games_alternates_each_game():
    assert server_after_games(1, 0) == 1
    assert server_after_games(1, 1) == 2
    assert server_after_games(1, 10) == 1
    assert server_after_games(2, 13) == 1


def test_first_server_follows_previous_set_game_parity(monkeypatch):
    from betdash.tennis import markov

    seen = []

    def fake_set(rng, p1, p2, first_server, tiebreak):
        seen.append(first_server)
        return (6, 4) if len(seen) == 1 else (6, 7) if len(seen) == 2 else (6, 0)

    monkeypatch.setattr(markov, "_simulate_set", fake_set)
    markov.markov_score_distribution(0.6, 0.4, best_of=3, simulations=1, seed=1)

    # 6-4 (10 games) keeps the first server; 6-7 (13 games) flips it.
    assert seen == [1, 1, 2]
