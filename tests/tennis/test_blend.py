from __future__ import annotations

from datetime import datetime, timezone

from betdash.db.repository import Repository
from betdash.normalize.models import CanonicalEvent
from betdash.tennis.blend import (
    blend_score_distributions,
    fit_blend_weight,
    fit_blend_weight_from_repository,
)


def test_blend_preserves_total_mass_and_union_of_atoms():
    empirical = {((6, 4), (6, 3)): 0.7, ((4, 6), (3, 6)): 0.3}
    markov = {((6, 4), (6, 3)): 0.4, ((7, 6), (6, 4)): 0.6}

    blended = blend_score_distributions(empirical, markov, 0.5)

    assert abs(sum(blended.values()) - 1.0) < 1e-9
    assert set(blended) == set(empirical) | set(markov)


def test_fit_blend_weight_prefers_accurate_provider_on_oof_pairs():
    correct = {((6, 4), (6, 3)): 0.9, ((4, 6), (3, 6)): 0.1}
    wrong = {((6, 4), (6, 3)): 0.1, ((4, 6), (3, 6)): 0.9}
    pairs = [
        {"empirical": correct, "markov": wrong, "actual": ((6, 4), (6, 3))},
        {"empirical": correct, "markov": wrong, "actual": ((6, 4), (6, 3))},
        {"empirical": correct, "markov": wrong, "actual": ((6, 4), (6, 3))},
    ]

    weight, losses = fit_blend_weight(pairs)

    assert weight > 0.5
    assert losses["empirical"] < losses["markov"]
    assert "blend" in losses


def test_fit_blend_weight_empty_returns_default():
    weight, losses = fit_blend_weight([])
    assert weight == 0.5
    assert losses == {}


def test_blend_empty_distributions_returns_empty():
    assert blend_score_distributions({}, {}, 0.5) == {}


def test_fit_blend_weight_from_repository(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    repo.upsert_canonical_event(
        CanonicalEvent(
            event_uid="e1",
            sport="tennis",
            league="ATP",
            participant_ids=("p1", "p2"),
            start_at=datetime.fromisoformat("2026-01-01T12:00:00+00:00"),
            mapping_confidence=1.0,
        )
    )
    with repo.connection() as conn:
        conn.execute(
            """
            INSERT INTO results(event_uid, participant_a, participant_b, score, league, event_date, source, comment)
            VALUES (?,?,?,?,?,?,?,?)
            """,
            ("e1", "p1", "p2", "6-4 6-3", "ATP", "2026-01-01", "test", ""),
        )
        conn.commit()
    correct = {((6, 4), (6, 3)): 0.9, ((4, 6), (3, 6)): 0.1}
    wrong = {((6, 4), (6, 3)): 0.1, ((4, 6), (3, 6)): 0.9}
    repo.save_score_distribution(
        {
            "event_uid": "e1",
            "model_run_id": "run1",
            "provider": "empirical",
            "observed_at": now.isoformat(),
            "distribution": correct,
            "p1_prob": 0.9,
            "blend_weight": 0.5,
        }
    )
    repo.save_score_distribution(
        {
            "event_uid": "e1",
            "model_run_id": "run1",
            "provider": "markov",
            "observed_at": now.isoformat(),
            "distribution": wrong,
            "p1_prob": 0.1,
            "blend_weight": 0.5,
        }
    )

    weight, losses = fit_blend_weight_from_repository(repo)
    assert weight >= 0.5
    assert "blend" in losses


def test_fit_blend_weight_matches_blended_distribution_loss():
    from betdash.tennis.blend import _log_loss, _p1_probability

    empirical = {((6, 4), (6, 3)): 0.7, ((4, 6), (3, 6)): 0.3}
    markov = {((6, 4), (6, 3)): 0.4, ((7, 6), (6, 4)): 0.6}
    pairs = [
        {"empirical": empirical, "markov": markov, "actual": ((6, 4), (6, 3))},
        {"empirical": empirical, "markov": markov, "actual": ((7, 6), (6, 4))},
    ]
    expected_best = min(
        _log_loss(
            pairs,
            lambda p, w=step / 20.0: _p1_probability(
                blend_score_distributions(p["empirical"], p["markov"], w)
            ),
        )
        for step in range(21)
    )

    weight, losses = fit_blend_weight(pairs)

    assert abs(losses["blend"] - expected_best) < 1e-9
    assert 0.0 <= weight <= 1.0
