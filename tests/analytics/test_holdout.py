from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

import pytest

from betdash.analytics.holdout import (
    bootstrap_delta_ci,
    evaluate_holdout,
    segment_report,
    time_holdout,
)

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)


def _row(
    days_ago: int,
    *,
    uid: str | None = None,
    model: float = 0.6,
    market: float = 0.5,
    actual: int = 1,
    coverage: int = 2,
    odds: float | None = 2.0,
    surface: str = "hard",
) -> dict:
    return {
        "event_uid": uid or f"e{days_ago}",
        "event_start_at": (NOW - timedelta(days=days_ago)).isoformat(),
        "model_prob": model,
        "market_prob": market,
        "actual": actual,
        "coverage": coverage,
        "odds": odds,
        "surface": surface,
    }


def test_time_holdout_keeps_newest_days_out_of_training():
    rows = [_row(day) for day in (90, 70, 30, 10, 1)]

    train, holdout = time_holdout(rows, days=60, now=NOW)

    assert [row["event_uid"] for row in train] == ["e90", "e70"]
    assert [row["event_uid"] for row in holdout] == ["e30", "e10", "e1"]
    assert all(id(a) != id(b) for a in train for b in holdout)


def test_time_holdout_treats_future_dated_rows_as_training():
    rows = [_row(1), _row(-5)]

    train, holdout = time_holdout(rows, days=60, now=NOW)

    assert [row["event_uid"] for row in train] == ["e-5"]
    assert [row["event_uid"] for row in holdout] == ["e1"]


def test_time_holdout_degrades_to_all_training_without_older_rows():
    rows = [_row(10), _row(1)]

    train, holdout = time_holdout(rows, days=60, now=NOW)

    assert len(train) == 2
    assert holdout == []


def test_time_holdout_zero_days_disables_the_split():
    rows = [_row(1)]

    train, holdout = time_holdout(rows, days=0, now=NOW)

    assert train == rows
    assert holdout == []


def test_evaluate_holdout_reports_model_advantage_over_market():
    rows = [
        _row(1, model=0.8, market=0.5, actual=1),
        _row(2, model=0.2, market=0.5, actual=0),
    ]

    report = evaluate_holdout(rows)

    assert report["n"] == 2
    assert report["accuracy"] == 1.0
    assert report["log_loss"] == pytest.approx(-math.log(0.8))
    assert report["brier"] == pytest.approx(0.04)
    assert report["market_log_loss"] == pytest.approx(-math.log(0.5))
    assert report["delta_log_loss"] == pytest.approx(-math.log(0.5) + math.log(0.8))
    assert report["delta_brier"] == pytest.approx(0.25 - 0.04)


def test_evaluate_holdout_without_market_prior_has_no_delta():
    report = evaluate_holdout([{"model_prob": 0.7, "actual": 1}])

    assert report["n"] == 1
    assert report["market_n"] == 0
    assert report["market_log_loss"] is None
    assert report["delta_log_loss"] is None


def test_bootstrap_delta_ci_covers_zero_for_null_model():
    rows = [
        _row(day, model=0.4 + (day % 3) * 0.1, market=0.4 + (day % 3) * 0.1, actual=day % 2)
        for day in range(1, 21)
    ]

    ci = bootstrap_delta_ci(rows, n=200, seed=7)

    assert ci["delta_log_loss"]["lo"] <= 0.0 <= ci["delta_log_loss"]["hi"]
    assert ci["excludes_zero"]["log_loss"] is False
    assert ci["favors_model"]["log_loss"] is False


def test_bootstrap_delta_ci_excludes_zero_for_clear_edge():
    rows = [
        _row(day, model=0.9 if day % 2 else 0.1, market=0.5, actual=day % 2) for day in range(1, 41)
    ]

    ci = bootstrap_delta_ci(rows, n=200, seed=7)

    assert ci["delta_log_loss"]["lo"] > 0
    assert ci["favors_model"]["log_loss"] is True
    assert ci["excludes_zero"]["log_loss"] is True


def test_bootstrap_delta_ci_is_seeded_and_reports_sample_count():
    rows = [_row(day, actual=day % 2) for day in range(1, 11)]

    first = bootstrap_delta_ci(rows, n=100, seed=7)
    second = bootstrap_delta_ci(rows, n=100, seed=7)

    assert first == second
    assert first["samples"] == 10
    assert first["resamples"] == 100


def test_bootstrap_delta_ci_with_too_few_rows_is_empty():
    ci = bootstrap_delta_ci([_row(1)], n=100, seed=7)

    assert ci["samples"] == 1
    assert ci["delta_log_loss"]["mean"] is None


def test_segment_report_slices_market_side_coverage_surface_and_odds():
    rows = [
        _row(1, market=0.7, coverage=2, odds=1.4, surface="hard"),
        _row(2, market=0.3, coverage=1, odds=2.0, surface="clay"),
        _row(3, market=0.2, coverage=3, odds=3.2, surface="clay"),
    ]

    report = segment_report(rows)

    assert set(report["market_side"]) == {"favorite", "underdog"}
    assert report["market_side"]["favorite"]["n"] == 1
    assert report["market_side"]["underdog"]["n"] == 2
    assert set(report["coverage"]) == {"<2", ">=2"}
    assert report["coverage"]["<2"]["n"] == 1
    assert report["coverage"][">=2"]["n"] == 2
    assert set(report["surface"]) == {"hard", "clay"}
    assert set(report["odds"]) == {"<=1.5", "1.5-2.5", ">2.5"}
    assert report["odds"][">2.5"]["n"] == 1
