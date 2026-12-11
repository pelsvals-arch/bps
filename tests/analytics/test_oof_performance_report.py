import pytest

from betdash.analytics.oof_performance import (
    calibration_holdout_metrics,
    oof_performance_report,
    split_oof_holdout,
)


def _row(event_uid, observed_at, model_prob=0.65, market_prob=0.55, actual=1, **extra):
    row = {
        "model_prob": model_prob,
        "market_prob": market_prob,
        "actual": actual,
        "odds": 2.0,
        "clv": 0.02 if actual else -0.01,
        "coverage": 2,
        "event_uid": event_uid,
        "market": "match_winner",
        "line": None,
        "observed_at": observed_at,
    }
    row.update(extra)
    return row


def test_oof_performance_report_reports_denominators_and_model_advantage():
    rows = [
        _row("e1", "2026-01-01T10:00:00+00:00"),
        _row(
            "e2",
            "2026-01-02T10:00:00+00:00",
            model_prob=0.35,
            market_prob=0.45,
            actual=0,
        ),
    ]
    report = oof_performance_report(rows, "data-1", "model-1")
    assert report["denominator"] == 2
    assert report["delta_log_loss"] > 0
    assert report["data_version"] == "data-1"
    assert report["model_version"] == "model-1"
    assert report["roi_denominator"] == 2
    assert report["clv_denominator"] == 2


def test_split_oof_holdout_is_chronological_and_disjoint():
    rows = [
        _row("e3", "2026-01-03T10:00:00+00:00"),
        _row("e1", "2026-01-01T10:00:00+00:00"),
        _row("e4", "2026-01-04T10:00:00+00:00"),
        _row("e2", "2026-01-02T10:00:00+00:00"),
    ]
    train, holdout = split_oof_holdout(rows, holdout_frac=0.5)
    assert [r["event_uid"] for r in train] == ["e1", "e2"]
    assert [r["event_uid"] for r in holdout] == ["e3", "e4"]
    assert all(id(a) != id(b) for a in train for b in holdout)


def test_missing_closing_rows_exclude_clv_but_keep_roi():
    rows = [
        _row("e1", "2026-01-01T10:00:00+00:00", clv=None),
        _row(
            "e2",
            "2026-01-02T10:00:00+00:00",
            model_prob=0.35,
            market_prob=0.45,
            actual=0,
            clv=None,
        ),
    ]
    report = oof_performance_report(rows)
    assert report["clv"] is None
    assert report["clv_denominator"] == 0
    assert report["roi"] == pytest.approx(0.0)
    assert report["roi_denominator"] == 2


def test_calibration_holdout_is_chronological_and_disjoint():
    rows = [
        _row("e1", "2026-01-01T10:00:00+00:00"),
        _row("e2", "2026-01-02T10:00:00+00:00", model_prob=0.35, market_prob=0.45, actual=0),
        _row("e3", "2026-01-03T10:00:00+00:00"),
        _row("e4", "2026-01-04T10:00:00+00:00", model_prob=0.35, market_prob=0.45, actual=0),
    ]
    metrics = calibration_holdout_metrics(rows, holdout_frac=0.5)
    assert metrics["holdout_denominator"] == 2
    assert metrics["holdout_log_loss"] is not None
    assert metrics["holdout_brier"] is not None
    assert metrics["holdout_blend_log_loss"] is not None


def test_zero_market_probability_is_not_scored_as_a_real_market():
    rows = [{"model_prob": 0.6, "market_prob": 0.0, "actual": 1, "coverage": 2}]

    report = oof_performance_report(rows)

    assert report["denominator"] == 0
    assert report["market_log_loss"] is None
    assert report["delta_log_loss"] is None
    assert calibration_holdout_metrics(rows)["holdout_denominator"] == 0


def test_report_skips_rows_with_non_finite_probabilities():
    rows = [_row("e1", "2026-01-01T10:00:00+00:00", model_prob=float("inf"))]

    report = oof_performance_report(rows)

    assert report["denominator"] == 0


def test_report_skips_rows_with_bad_coverage_and_clv():
    rows = [
        _row("e1", "2026-01-01T10:00:00+00:00", coverage="bad"),
        _row("e2", "2026-01-02T10:00:00+00:00", coverage=1),
        _row("e3", "2026-01-03T10:00:00+00:00", coverage=2, clv="oops"),
    ]

    report = oof_performance_report(rows)

    assert report["denominator"] == 3
    # A single book is a valid source now, so only the malformed coverage row is skipped.
    assert report["roi_denominator"] == 2
    assert report["clv_denominator"] == 1
