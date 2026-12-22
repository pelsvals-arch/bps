from __future__ import annotations

from types import SimpleNamespace

import pytest

from betdash.tennis.blend import (
    _actual_p1,
    _log_loss,
    _p1_probability,
    blend_score_distributions,
    fit_blend_weight,
    fit_blend_weight_from_repository,
)


def test_p1_probability_of_empty_distribution_is_neutral() -> None:
    assert _p1_probability({}) == 0.5


def test_actual_p1_accepts_flat_pairs_and_rejects_ties_and_garbage() -> None:
    assert _actual_p1("not-a-score") is None
    assert _actual_p1((2, 1)) == 1.0
    assert _actual_p1((1, 2)) == 0.0
    assert _actual_p1(((6, 4), (3, 6))) is None
    assert _actual_p1(((6, 4), (4, 6), (6, 3))) == 1.0
    assert _actual_p1(((6, 4), "x")) is None


def test_log_loss_skips_pairs_without_an_actual() -> None:
    assert _log_loss([{"actual": None}], lambda pair: 0.5) == 0.0


def test_blend_of_empty_distributions_is_empty() -> None:
    assert blend_score_distributions({}, {}, 0.5) == {}


def test_fit_blend_weight_without_pairs_defaults_to_half() -> None:
    assert fit_blend_weight([]) == (0.5, {})


def test_fit_blend_weight_from_repository_skips_incomplete_and_flips_orientation() -> None:
    empirical = {((6, 4), (6, 3)): 0.6, ((4, 6), (3, 6)): 0.4}
    markov = {((6, 4), (6, 3)): 0.5, ((4, 6), (3, 6)): 0.5}
    distributions = [
        # Same run, only empirical: incomplete pair, skipped.
        {
            "event_uid": "E1",
            "model_run_id": "R0",
            "provider": "empirical",
            "distribution": empirical,
        },
        # Complete pair for run R1.
        {
            "event_uid": "E1",
            "model_run_id": "R1",
            "provider": "empirical",
            "distribution": empirical,
        },
        {"event_uid": "E1", "model_run_id": "R1", "provider": "markov", "distribution": markov},
        # Complete pair but no final result for E2: skipped.
        {
            "event_uid": "E2",
            "model_run_id": "R2",
            "provider": "empirical",
            "distribution": empirical,
        },
        {"event_uid": "E2", "model_run_id": "R2", "provider": "markov", "distribution": markov},
    ]
    repo = SimpleNamespace(
        score_distributions=lambda: distributions,
        events_for_resolution=lambda: [
            SimpleNamespace(event_uid="E1", participant_ids=["name:Player A"]),
        ],
        results=lambda: [
            {"event_uid": "E1", "participant_a": "Player B", "score": "6-4 6-3"},
            {"event_uid": "E1", "participant_a": "Player B", "score": ""},
            {"event_uid": "E2", "participant_a": "Player A", "score": "6-4 6-3"},
        ],
    )

    weight, losses = fit_blend_weight_from_repository(repo)

    assert 0.0 <= weight <= 1.0
    assert set(losses) == {"empirical", "markov", "blend"}
    assert all(value >= 0.0 for value in losses.values())


def test_fit_blend_weight_from_repository_without_events_keeps_result_sets() -> None:
    # Identical distributions tie at every weight, so the first strict
    # improvement wins and the fitted weight is 0.0.
    distribution = {((6, 4), (6, 3)): 1.0}
    repo = SimpleNamespace(
        score_distributions=lambda: [
            {
                "event_uid": "E1",
                "model_run_id": "R1",
                "provider": "empirical",
                "distribution": distribution,
            },
            {
                "event_uid": "E1",
                "model_run_id": "R1",
                "provider": "markov",
                "distribution": distribution,
            },
        ],
        events_for_resolution=lambda: [],
        results=lambda: [{"event_uid": "E1", "participant_a": "Someone", "score": "6-4 6-3"}],
    )

    weight, losses = fit_blend_weight_from_repository(repo)

    assert weight == 0.0
    # The atom is a p1 win, so the probability is clamped to 1 - 1e-6.
    assert losses["blend"] == pytest.approx(0.0, abs=1e-5)


def test_fit_blend_weight_from_repository_prefers_linked_winner_labels() -> None:
    # p1 wins every set; a linked settlement says p1 lost. The label must win.
    winning = {((6, 4), (6, 3)): 0.99, ((4, 6), (3, 6)): 0.01}
    repo = SimpleNamespace(
        score_distributions=lambda: [
            {
                "event_uid": "E1",
                "model_run_id": "R1",
                "provider": "empirical",
                "distribution": winning,
            },
            {
                "event_uid": "E1",
                "model_run_id": "R1",
                "provider": "markov",
                "distribution": winning,
            },
        ],
        events_for_resolution=lambda: [],
        results=lambda: [],
        linked_result_actuals=lambda: {"E1": {"actual": 0, "score": "4-6 3-6"}},
    )

    weight, losses = fit_blend_weight_from_repository(repo)

    assert 0.0 <= weight <= 1.0
    assert losses["empirical"] > 3.0


def test_fit_blend_weight_from_repository_uses_linked_results() -> None:
    empirical = {((6, 4), (6, 3)): 0.6, ((4, 6), (3, 6)): 0.4}
    markov = {((6, 4), (6, 3)): 0.5, ((4, 6), (3, 6)): 0.5}
    repo = SimpleNamespace(
        score_distributions=lambda: [
            {
                "event_uid": "E1",
                "model_run_id": "R1",
                "provider": "empirical",
                "distribution": empirical,
            },
            {"event_uid": "E1", "model_run_id": "R1", "provider": "markov", "distribution": markov},
        ],
        events_for_resolution=lambda: [
            SimpleNamespace(event_uid="E1", participant_ids=["name:Player A"]),
        ],
        # The result carries another uid: only the link connects them.
        results=lambda: [{"event_uid": "te:1", "participant_a": "Player A", "score": "6-4 6-3"}],
        linked_result_rows=lambda: {
            "E1": {"event_uid": "te:1", "participant_a": "Player A", "score": "6-4 6-3"}
        },
    )

    weight, losses = fit_blend_weight_from_repository(repo)

    assert 0.0 <= weight <= 1.0
    assert set(losses) == {"empirical", "markov", "blend"}


def test_fit_blend_weight_keeps_newest_distribution_per_provider() -> None:
    fresh = {((6, 4), (6, 3)): 0.95, ((4, 6), (3, 6)): 0.05}
    stale = {((6, 4), (6, 3)): 0.05, ((4, 6), (3, 6)): 0.95}
    neutral = {((6, 4), (6, 3)): 0.5, ((4, 6), (3, 6)): 0.5}

    def rows(event_uids=None):
        # Rows stream newest first, as the repository iterator does.
        yield {
            "event_uid": "E1",
            "model_run_id": "R1",
            "provider": "empirical",
            "distribution": fresh,
        }
        yield {
            "event_uid": "E1",
            "model_run_id": "R1",
            "provider": "markov",
            "distribution": neutral,
        }
        yield {
            "event_uid": "E1",
            "model_run_id": "R1",
            "provider": "empirical",
            "distribution": stale,
        }
        yield {
            "event_uid": "E1",
            "model_run_id": "R1",
            "provider": "markov",
            "distribution": neutral,
        }

    repo = SimpleNamespace(
        iter_score_distributions=rows,
        events_for_resolution=lambda: [
            SimpleNamespace(event_uid="E1", participant_ids=["name:Player A"]),
        ],
        results=lambda: [{"event_uid": "E1", "participant_a": "Player A", "score": "6-4 6-3"}],
    )

    weight, losses = fit_blend_weight_from_repository(repo)

    # p1 won and the fresh empirical row picked p1, so its loss stays small.
    assert losses["empirical"] < 0.2
    assert weight > 0.5
