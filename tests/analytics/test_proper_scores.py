import math

import pytest

from betdash.analytics.proper_scores import (
    brier_decomposition,
    brier_score,
    calibration_slope_intercept,
    log_loss,
    roc_auc,
)


def test_log_loss_and_brier_known_values():
    pairs = [(0.9, 1), (0.8, 1), (0.3, 0), (0.1, 0)]
    assert brier_score(pairs) == pytest.approx((0.01 + 0.04 + 0.09 + 0.01) / 4)
    expected = -(math.log(0.9) + math.log(0.8) + math.log(0.7) + math.log(0.9)) / 4
    assert log_loss(pairs) == pytest.approx(expected)


def test_empty_and_invalid_inputs():
    assert log_loss([]) is None
    assert brier_score([]) is None
    assert brier_score([(0.5, 2)]) is None
    assert roc_auc([(0.5, 0)]) is None
    assert log_loss([("oops", 1), (float("nan"), 0)]) is None


def test_roc_auc_perfect_and_reversed():
    perfect = [(0.1, 0), (0.2, 0), (0.8, 1), (0.9, 1)]
    assert roc_auc(perfect) == 1.0
    assert roc_auc([(prob, 1 - outcome) for prob, outcome in perfect]) == 0.0


def test_roc_auc_ties_average():
    assert roc_auc([(0.5, 0), (0.5, 1)]) == 0.5


def test_brier_decomposition_identity():
    pairs = [
        (0.05, 0),
        (0.15, 0),
        (0.35, 1),
        (0.45, 0),
        (0.65, 1),
        (0.75, 1),
        (0.95, 1),
        (0.85, 0),
    ]
    decomposition = brier_decomposition(pairs, bins=10)
    assert decomposition["binned_brier"] == pytest.approx(
        decomposition["reliability"] - decomposition["resolution"] + decomposition["uncertainty"]
    )


def test_calibration_slope_identity_on_two_groups():
    pairs = [(0.2, 0)] * 8 + [(0.2, 1)] * 2 + [(0.8, 0)] * 2 + [(0.8, 1)] * 8
    fit = calibration_slope_intercept(pairs)
    assert fit["slope"] == pytest.approx(1.0, abs=1e-3)
    assert fit["intercept"] == pytest.approx(0.0, abs=1e-3)


def test_calibration_slope_none_for_degenerate_input():
    assert calibration_slope_intercept([(0.5, 1)] * 20)["slope"] is None
    assert calibration_slope_intercept([(0.5, 1)])["slope"] is None


def test_calibration_slope_stops_when_design_is_singular():
    # All logits are equal, so the Hessian determinant is zero on the first pass.
    fit = calibration_slope_intercept([(0.5, 1), (0.5, 0)] * 5)
    assert fit == {"slope": 1.0, "intercept": 0.0}
