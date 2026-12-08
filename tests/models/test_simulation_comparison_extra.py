"""Edge-case coverage for backend simulation comparison helpers."""

from __future__ import annotations

from typing import Any

from betdash.models import simulation_comparison as sim
from betdash.models.simulation_comparison import (
    _base_distributions,
    _conditioned_pairs,
    summarize_backend_simulation,
)


def _features() -> dict[str, Any]:
    return {
        "p1_srv_win": 0.68,
        "p2_srv_win": 0.55,
        "p1_ret_win": 0.45,
        "p2_ret_win": 0.32,
        "best_of": 3,
    }


def _row(**extra: Any) -> dict[str, Any]:
    row: dict[str, Any] = {"event_uid": "e1", "features": _features()}
    row.update(extra)
    return row


def test_base_distributions_reuses_markov_exact_empirical_and_blend_cache(monkeypatch):
    calls = {"empirical": 0}

    def fake_empirical(repo, p1, p2, target):
        calls["empirical"] += 1
        return {((6, 4), (6, 3)): 0.6, ((4, 6), (3, 6)): 0.4}

    monkeypatch.setattr(
        "betdash.tennis.empirical_provider.empirical_provider_distribution", fake_empirical
    )
    repo = object()
    row = _row(p1="name:A", p2="name:B")
    cache: dict[tuple[Any, ...], dict[Any, float]] = {}

    first = _base_distributions(row, repo=repo, simulations=100, dist_cache=cache)
    second = _base_distributions(row, repo=repo, simulations=100, dist_cache=cache)

    assert set(second) == {"markov", "exact_dp", "empirical", "blend"}
    assert second["blend"] == first["blend"]
    assert calls["empirical"] == 1


def test_base_distributions_defaults_non_mapping_features(monkeypatch):
    monkeypatch.setattr(
        "betdash.tennis.empirical_provider.empirical_provider_distribution",
        lambda repo, p1, p2, target: {},
    )

    dists = _base_distributions(
        _row(features="not-a-mapping", p1="name:A", p2="name:B"), repo=object()
    )

    assert "markov" in dists
    assert "empirical" not in dists


def test_base_distributions_survives_markov_failure(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("markov failed")

    monkeypatch.setattr(sim, "markov_score_distribution", boom)

    dists = _base_distributions(_row(), simulations=100)

    assert "markov" not in dists
    assert "exact_dp" in dists


def test_base_distributions_survives_exact_dp_failure(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("exact failed")

    monkeypatch.setattr(sim, "exact_score_distribution", boom)

    dists = _base_distributions(_row(), simulations=100)

    assert "markov" in dists
    assert "exact_dp" not in dists


def test_base_distributions_ignores_empirical_failure(monkeypatch):
    def boom(repo, p1, p2, target):
        raise RuntimeError("no empirical data")

    monkeypatch.setattr("betdash.tennis.empirical_provider.empirical_provider_distribution", boom)

    dists = _base_distributions(_row(p1="name:A", p2="name:B"), repo=object(), simulations=100)

    assert "empirical" not in dists
    assert "markov" in dists


def test_conditioned_pairs_skips_failed_and_empty_conditioning(monkeypatch):
    outcomes = iter([RuntimeError("bad conditioning"), {}])

    def flaky(distribution, probability):
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(sim, "condition_distribution_on_win_prob", flaky)
    row = _row()
    base = {id(row): {"first": {((6, 4), (6, 3)): 1.0}, "second": {((6, 4), (6, 3)): 1.0}}}

    assert _conditioned_pairs([(0.6, 1, row)], base) == {}


def test_summarize_backend_simulation_handles_malformed_payloads():
    report = {
        "bad-engines": {"engines": ["not", "a", "mapping"]},
        "scalar-path": {"engines": {"markov": {"winner": 0.5}}},
        "non-finite": {"engines": {"markov": {"winner": {"log_loss": float("inf")}}}},
        "bad-samples": {"engines": {"markov": {"winner": {"log_loss": 0.3, "samples": "n/a"}}}},
    }

    summary = summarize_backend_simulation(report)

    assert summary["winner_log_loss"]["backend"] == "bad-samples"
    assert summary["winner_log_loss"]["value"] == 0.3
    assert summary["winner_log_loss"]["samples"] is None
    assert "score_log_loss" not in summary
