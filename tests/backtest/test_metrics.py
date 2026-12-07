from __future__ import annotations

from datetime import datetime, timezone

from betdash.backtest import metrics
from betdash.backtest.engine import BacktestReport, PredictionRecord

NOW = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)
START = datetime(2026, 1, 10, 18, 0, tzinfo=timezone.utc)


def test_metrics_all_returns_required_keys():
    pred = PredictionRecord(
        event_uid="e1",
        market="match_winner",
        outcome="p1",
        odds_decimal=2.0,
        model_prob=0.6,
        observed_at=NOW,
        event_start_at=START,
        actual=1,
        clv=0.05,
    )
    report = BacktestReport(predictions=[pred], clv_sample_count=1, signals=[])
    result = metrics.all(report)
    for key in ["brier", "log_loss", "clv", "roi", "hit_rate", "max_drawdown"]:
        assert key in result


def _prediction(prob, actual):
    return PredictionRecord(
        event_uid="e1",
        market="match_winner",
        outcome="p1",
        odds_decimal=2.0,
        model_prob=prob,
        observed_at=NOW,
        event_start_at=START,
        actual=actual,
    )


def test_hit_rate_is_thresholded_accuracy_not_outcome_base_rate():
    preds = [_prediction(0.9, 1), _prediction(0.8, 1), _prediction(0.2, 0)]
    # The outcome base rate is 2/3, but every thresholded call is correct.
    assert metrics.hit_rate(preds) == 1.0

    mixed = [_prediction(0.9, 1), _prediction(0.8, 0), _prediction(0.2, 1), _prediction(0.1, 0)]
    assert metrics.hit_rate(mixed) == 0.5
