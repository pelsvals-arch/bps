"""Edge-case coverage for holdout splitting, validation and segment slicing."""

from __future__ import annotations

import math
from datetime import datetime, timezone

from betdash.analytics.holdout import (
    _percentile,
    bootstrap_delta_ci,
    evaluate_holdout,
    segment_report,
    to_datetime,
)

NAIVE = datetime(2026, 1, 1, 12, 0)


def test_to_datetime_treats_naive_datetimes_as_utc():
    assert to_datetime(NAIVE) == NAIVE.replace(tzinfo=timezone.utc)
    assert to_datetime(None) is None


def test_to_datetime_rejects_unparseable_values():
    assert to_datetime("not-a-date") is None


def test_to_datetime_converts_aware_strings_to_utc():
    assert to_datetime("2026-01-01T12:00:00+02:00") == datetime(
        2026, 1, 1, 10, 0, tzinfo=timezone.utc
    )


def test_evaluate_holdout_skips_rows_with_unusable_probabilities():
    rows = [
        {"model_prob": 0.7, "actual": 1},
        {"actual": 1},  # missing model_prob
        {"model_prob": "x", "actual": 0},
        {"model_prob": 0.5, "actual": 2},  # actual must be 0 or 1
        {"model_prob": float("nan"), "actual": 1},
        {"model_prob": 0.6, "actual": 1, "market_prob": 1.5},  # market out of range
        {"model_prob": 0.6, "actual": 0, "market_prob": float("nan")},
    ]

    report = evaluate_holdout(rows)

    assert report["n"] == 3
    assert report["market_n"] == 0
    assert report["market_log_loss"] is None


def test_bootstrap_delta_ci_skips_rows_without_market_or_valid_probability():
    rows = [
        {"model_prob": 0.6, "actual": 1},  # no market price
        {"market_prob": 0.5, "actual": 1},  # no usable model probability
        {"model_prob": 0.7, "actual": 1, "market_prob": 0.5},
        {"model_prob": 0.4, "actual": 0, "market_prob": 0.5},
    ]

    ci = bootstrap_delta_ci(rows, n=100, seed=7)

    assert ci["samples"] == 2
    assert ci["resamples"] == 100


def test_percentile_handles_empty_single_and_exact_positions():
    assert math.isnan(_percentile([], 0.5))
    assert _percentile([3.0], 0.9) == 3.0
    assert _percentile([1.0, 2.0, 3.0], 0.5) == 2.0


def test_segment_report_tolerates_odd_fields_and_skips_invalid_rows():
    rows = [
        {
            "model_prob": 0.6,
            "actual": 1,
            "market_prob": 0.5,
            "coverage": "many",
            "odds": "oops",
        },
        {
            "model_prob": 0.6,
            "actual": 1,
            "market_prob": None,
            "coverage": 3,
            "offered_odds": 2.0,
        },
        {"model_prob": 0.6, "actual": 1, "market_prob": 0.5, "odds": None},
        {"model_prob": 0.5, "actual": 5},  # invalid, must not appear anywhere
    ]

    report = segment_report(rows)

    assert report["coverage"]["<2"]["n"] == 2
    assert report["coverage"][">=2"]["n"] == 1
    assert set(report["odds"]) == {"1.5-2.5"}
    assert report["market_side"]["favorite"]["n"] == 2
