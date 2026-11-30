from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.models.trainer import Trainer

_OOF_ROWS = [
    (
        0.65,
        1,
        {
            "event_uid": "e1",
            "market": "match_winner",
            "outcome": "p1",
            "observed_at": "2026-01-01T10:00:00+00:00",
            "odds_decimal": 2.0,
            "market_p1": 0.55,
            "market_coverage": 2,
            "offered_odds": 2.0,
            "clv": 0.02,
        },
    ),
    (
        0.35,
        0,
        {
            "event_uid": "e2",
            "market": "match_winner",
            "outcome": "p1",
            "observed_at": "2026-01-02T10:00:00+00:00",
            "odds_decimal": 2.0,
            "market_p1": 0.45,
            "market_coverage": 2,
            "offered_odds": 2.0,
            "clv": -0.01,
        },
    ),
]


def test_trainer_metrics_include_oof_performance_keys(tmp_path):
    db = str(tmp_path / "metrics.sqlite")
    trainer = Trainer(Repository(db), Settings(db_path=db))

    metrics = trainer._build_metrics([], [], {"folds": []}, oof_rows=_OOF_ROWS)

    for key in (
        "oof_roi",
        "oof_clv",
        "oof_max_drawdown",
        "oof_delta_log_loss",
        "oof_denominator",
        "holdout_log_loss",
        "data_version",
    ):
        assert key in metrics
    assert metrics["oof_denominator"] == 2
    assert metrics["data_version"]
    assert metrics["model_backend"]
