from __future__ import annotations

from betdash.db.repository import Repository, init_db
from betdash.models.trainer import Trainer
from betdash.normalize.models import CanonicalEvent


def test_build_prediction_reasons_includes_key_factors() -> None:
    event = CanonicalEvent(
        event_uid="e1",
        sport="tennis",
        league="ATP",
        participant_ids=["p1", "p2"],
        start_at="2026-12-03T12:00:00Z",
        mapping_confidence=1.0,
    )
    features = {
        "p1_elo_sackmann": 1800.0,
        "p2_elo_sackmann": 1700.0,
        "p1_surface_elo": 1750.0,
        "p2_surface_elo": 1680.0,
        "surface_name": "hard",
        "p1_rank": 10.0,
        "p2_rank": 25.0,
        "p1_form": 0.7,
        "p2_form": 0.5,
        "h2h_p1": 0.6,
        "p1_rest_days": 3.0,
        "p2_rest_days": 5.0,
    }
    reasons = Trainer._build_prediction_reasons(
        event,
        features,
        p1_prob=0.62,
        market_p1=0.58,
        market_coverage=3,
        score_distribution=None,
        model={"type": "logreg"},
    )
    text = " ".join(reasons)
    assert "Оценка модели (logreg)" in text
    assert "Elo Sackmann" in text
    assert "Surface Elo" in text
    assert "рейтинг" in text
    assert "форма" in text
    assert "H2H P1" in text
    assert "Рынок P1" in text
    assert "Исследовательский прогноз" in text

    fallback = Trainer._build_prediction_reasons(
        event,
        features,
        p1_prob=0.5,
        market_p1=0.58,
        market_coverage=3,
        score_distribution=None,
        model=None,
    )
    fallback_text = " ".join(fallback)
    assert "fallback" in fallback_text.lower()
    assert "Контекст факторов (не драйвер модели)" in fallback_text

    sackmann_fallback = Trainer._build_prediction_reasons(
        event,
        features,
        p1_prob=0.57,
        market_p1=0.58,
        market_coverage=3,
        score_distribution=None,
        model={"type": "elo_sackmann_fallback"},
    )
    sackmann_text = " ".join(sackmann_fallback)
    assert "Sackmann Elo" in sackmann_text
    assert "обученная модель недоступна" in sackmann_text
    assert "Контекст факторов (база — Sackmann Elo; прочие факторы — контекст)" in sackmann_text


def test_build_prediction_reasons_ignores_non_numeric_features() -> None:
    event = CanonicalEvent(
        event_uid="e1",
        sport="tennis",
        league="ATP",
        participant_ids=["p1", "p2"],
        start_at="2026-12-03T12:00:00Z",
        mapping_confidence=1.0,
    )

    reasons = Trainer._build_prediction_reasons(
        event,
        {"p1_elo_sackmann": "not-a-number", "p2_elo_sackmann": 1700.0},
        p1_prob=0.5,
        market_p1=None,
        market_coverage=0,
        score_distribution=None,
    )

    assert not any("Elo Sackmann" in reason for reason in reasons)


def test_predictions_roundtrip_reasons(tmp_path) -> None:
    db = tmp_path / "t.db"
    init_db(str(db))
    repo = Repository(str(db))
    repo.save_predictions(
        [
            {
                "model_run_id": "r1",
                "event_uid": "e1",
                "market": "match_winner",
                "outcome": "p1",
                "model_prob": 0.62,
                "observed_at": "2026-12-02T00:00:00Z",
                "reasons": ["Модель P1: 62.0%", "Elo Sackmann: 1800 vs 1700 (P1 +100)"],
            }
        ]
    )
    rows = repo.predictions(model_run_id="r1")
    assert len(rows) == 1
    assert rows[0]["reasons"] == ["Модель P1: 62.0%", "Elo Sackmann: 1800 vs 1700 (P1 +100)"]
