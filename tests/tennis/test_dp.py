from __future__ import annotations

from betdash.tennis.dp import exact_score_distribution


def test_exact_score_distribution_bo3_valid():
    dist = exact_score_distribution(0.62, 0.58, best_of=3, tiebreak=True)
    assert dist
    assert abs(sum(dist.values()) - 1.0) < 1e-9
    assert all(len(atom) in (2, 3) for atom in dist)
    # stronger server should win more often
    p1 = sum(
        p for atom, p in dist.items() if sum(a > b for a, b in atom) > sum(b > a for a, b in atom)
    )
    assert p1 > 0.5


def test_exact_score_distribution_bo5_valid():
    dist = exact_score_distribution(0.6, 0.6, best_of=5, tiebreak=True)
    assert dist
    assert abs(sum(dist.values()) - 1.0) < 1e-9
    assert all(3 <= len(atom) <= 5 for atom in dist)


def test_exact_score_distribution_handles_bad_input():
    # bad point prob falls back to 0.5 internally
    dist = exact_score_distribution("bad", 0.5, best_of=3, tiebreak=True)  # type: ignore[arg-type]
    assert dist
    assert abs(sum(dist.values()) - 1.0) < 1e-9
