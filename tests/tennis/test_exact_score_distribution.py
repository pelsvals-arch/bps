import pytest

from betdash.tennis.dp import exact_score_distribution
from betdash.tennis.markov import markov_score_distribution


def _p1_winner_prob(distribution):
    return sum(
        probability
        for atom, probability in distribution.items()
        if sum(left > right for left, right in atom) > sum(left < right for left, right in atom)
    )


def test_exact_distribution_is_normalized_and_valid():
    distribution = exact_score_distribution(0.60, 0.60, best_of=3)

    assert sum(distribution.values()) == pytest.approx(1.0, abs=1e-12)
    assert all(len(atom) in (2, 3) for atom in distribution)
    assert all(0 <= a <= 7 and 0 <= b <= 7 for atom in distribution for a, b in atom)


def test_exact_distribution_is_symmetric_for_equal_players():
    distribution = exact_score_distribution(0.60, 0.60, best_of=3)

    assert _p1_winner_prob(distribution) == pytest.approx(0.5, abs=1e-12)


def test_exact_distribution_favours_the_stronger_server():
    strong = exact_score_distribution(0.65, 0.55, best_of=3)

    assert _p1_winner_prob(strong) > 0.80


def _mean_total_games(distribution):
    return sum(
        sum(left + right for left, right in atom) * probability
        for atom, probability in distribution.items()
    )


def test_monte_carlo_agrees_with_exact_distribution():
    exact = exact_score_distribution(0.60, 0.60, best_of=3)
    simulated = markov_score_distribution(0.60, 0.60, best_of=3, simulations=20000, seed=3)

    assert _p1_winner_prob(simulated) == pytest.approx(_p1_winner_prob(exact), abs=0.01)
    assert _mean_total_games(simulated) == pytest.approx(_mean_total_games(exact), abs=0.25)
