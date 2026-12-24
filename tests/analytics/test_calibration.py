from __future__ import annotations

import math

from betdash.analytics.calibration import (
    apply_blend,
    calibration_report,
    fit_blend_alpha,
    fit_isotonic,
    kelly_fraction,
    market_comparison,
    predict_isotonic,
)


def _brier(pairs):
    return sum((p - a) ** 2 for p, a in pairs) / len(pairs)


def test_isotonic_fit_reduces_brier_on_overconfident_predictions():
    pairs = [(0.9, 0), (0.8, 0), (0.2, 0), (0.1, 0), (0.85, 1), (0.75, 1), (0.3, 1), (0.15, 1)]
    breaks = fit_isotonic(pairs)
    calibrated = predict_isotonic(breaks, [p for p, _ in pairs])

    assert _brier(list(zip(calibrated, [a for _, a in pairs], strict=False))) < _brier(pairs)


def test_calibration_report_exposes_bin_gaps():
    pairs = [(0.2, 0), (0.25, 0), (0.8, 0), (0.85, 1)]
    report = calibration_report(pairs, bins=2)

    assert report["n"] == 4
    assert math.isfinite(report["brier"])
    assert math.isfinite(report["log_loss"])
    assert any(abs(b["avg_pred"] - b["avg_actual"]) > 0.1 for b in report["bins"])


def test_calibration_bins_partition_the_sample():
    pairs = [(0.05, 0), (0.15, 0), (0.25, 1), (0.55, 1), (0.65, 0), (0.85, 1), (0.95, 1)]

    report = calibration_report(pairs)

    assert sum(int(bucket["count"]) for bucket in report["bins"]) == report["n"]
    assert len(report["bins"]) <= 10


def test_calibration_bins_expose_error_direction():
    over = calibration_report([(0.9, 0)] * 5)
    under = calibration_report([(0.1, 1)] * 5)

    assert over["bins"][0]["direction"] == "over"
    assert under["bins"][0]["direction"] == "under"


def test_market_comparison_scores_model_against_devigged_market():
    rows = [
        (0.60, 0.55, 1),
        (0.40, 0.45, 0),
        (0.70, 0.65, 1),
        (0.30, 0.35, 0),
    ]
    result = market_comparison(rows)

    assert result["n"] == 4
    assert result["log_loss_model"] is not None
    assert result["log_loss_market"] is not None
    assert result["delta_log_loss"] is not None
    assert result["log_loss_model"] < result["log_loss_market"]
    assert result["delta_log_loss"] > 0


def test_blend_ignores_market_when_coverage_is_below_two():
    assert apply_blend(0.60, 0.90, 0.0) == 0.60


def test_kelly_half_cap_and_floor():
    assert round(kelly_fraction(0.55, 2.0), 6) == 0.05
    assert kelly_fraction(0.95, 2.0) == 0.08
    assert kelly_fraction(0.40, 2.0) == 0.0


def test_fit_blend_alpha_prefers_accurate_model():
    pairs = [(0.70, 0.55, 1), (0.30, 0.45, 0), (0.60, 0.55, 1), (0.40, 0.45, 0)]
    assert fit_blend_alpha(pairs) == 0.0
