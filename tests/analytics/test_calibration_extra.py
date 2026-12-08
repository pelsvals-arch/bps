from __future__ import annotations

import math

import pytest

from betdash.analytics.calibration import (
    _apply_spec,
    _calibration_method,
    _clean_breakpoints,
    _clean_pairs,
    _spec_for_method,
    apply_market_calibration,
    calibration_group_counts,
    fit_isotonic,
    fit_platt,
    kelly_fraction,
    migrate_calibration_checkpoint,
    predict_isotonic,
    predict_platt,
)


def test_clean_pairs_drops_unconvertible_and_out_of_range_rows() -> None:
    pairs = [
        ("x", 1),
        (0.5, "x"),
        (0.5, 2),
        (float("nan"), 1),
        (0.4, 1),
    ]
    assert _clean_pairs(pairs) == [(pytest.approx(0.4), 1)]


def test_fit_isotonic_of_empty_input_is_empty() -> None:
    assert fit_isotonic([]) == []


def test_predict_isotonic_without_breakpoints_returns_inputs() -> None:
    assert predict_isotonic([], [0.2, 0.8]) == [0.2, 0.8]


def test_predict_isotonic_handles_bad_probabilities_and_gaps() -> None:
    breakpoints = [(0.1, 0.2, 0.3)]
    out = predict_isotonic(breakpoints, ["bad", 0.15, 0.9])
    assert out == [0.3, 0.3, 0.3]


def test_fit_platt_with_degenerate_hessian_does_not_crash() -> None:
    model = fit_platt([(0.5, 0), (0.5, 1)])
    assert model is not None
    assert set(model) == {"a", "b", "n"}


def test_predict_platt_handles_bad_inputs() -> None:
    out = predict_platt({"a": 1.0, "b": 0.0}, ["bad", 0.3])
    assert len(out) == 2
    assert all(0.0 <= value <= 1.0 for value in out)


def test_clean_breakpoints_rejects_non_lists_bad_items_and_non_finite() -> None:
    assert _clean_breakpoints("nope") == []
    assert _clean_breakpoints([("a", "b", "c")]) == []
    assert _clean_breakpoints([(0.1, 0.2, float("nan"))]) == []
    assert _clean_breakpoints([(0.2, 0.1, 0.5)]) == [(0.1, 0.2, 0.5)]


def test_migrate_checkpoint_handles_every_shape() -> None:
    assert migrate_calibration_checkpoint("nope") == {}
    assert migrate_calibration_checkpoint([("a", "b", "c")]) == {}
    assert migrate_calibration_checkpoint({"unknown": [(0.1, 0.2, 0.3)]}) == {}
    assert migrate_calibration_checkpoint({"match_winner": [(0.1, 0.2, 0.3)]}) == {
        "match_winner": {"breakpoints": [(0.1, 0.2, 0.3)], "n": None}
    }
    migrated = migrate_calibration_checkpoint(
        {
            "match_winner": {
                "breakpoints": [(0.1, 0.2, 0.3)],
                "n": "bad",
                "platt": {"a": "bad", "b": 0},
                "shrink": "bad",
                "method": "isotonic",
            },
            "total_games": {
                "breakpoints": [(0.1, 0.2, 0.3)],
                "platt": {"a": 1, "b": 0},
                "shrink": 2.0,
                "method": "",
            },
        }
    )
    assert migrated["match_winner"]["n"] is None
    assert "platt" not in migrated["match_winner"]
    assert "shrink" not in migrated["match_winner"]
    assert migrated["match_winner"]["method"] == "isotonic"
    assert migrated["total_games"]["platt"] == {"a": 1.0, "b": 0.0}
    assert migrated["total_games"]["shrink"] == 1.0
    assert "method" not in migrated["total_games"]


def test_calibration_method_prefers_explicit_then_fallbacks() -> None:
    assert _calibration_method({"method": "custom"}) == "custom"
    assert _calibration_method({"platt": {"a": 1, "b": 0}}) == "platt"
    assert _calibration_method({"shrink": "bad"}) == "identity"
    assert _calibration_method({"shrink": 0.3}) == "isotonic_shrunk"


def test_apply_spec_platt_without_model_and_invalid_shrink() -> None:
    assert _apply_spec({"method": "platt"}, 0.4) == pytest.approx(0.4)
    shrunk = _apply_spec(
        {"method": "isotonic_shrunk", "shrink": "bad", "breakpoints": [(0.1, 0.9, 0.8)]},
        0.5,
    )
    # An unparsable shrink falls back to 0.0, so the isotonic value wins.
    assert shrunk == pytest.approx(0.8)


def test_apply_market_calibration_handles_invalid_inputs_and_small_samples() -> None:
    raw, group, samples = apply_market_calibration({}, "match_winner", "x")
    assert (raw, group, samples) == (0.5, "match_winner", 0)
    raw, _group, _samples = apply_market_calibration({}, "match_winner", float("nan"))
    assert raw == 0.5
    calibration = {"match_winner": {"breakpoints": [(0.1, 0.9, 0.8)], "n": "bad"}}
    raw, _group, samples = apply_market_calibration(calibration, "match_winner", 0.5)
    # An unparsable count becomes 0, which still passes min_samples=0 and applies the curve.
    assert (raw, samples) == (0.8, 0)
    calibration = {"match_winner": {"breakpoints": [(0.1, 0.9, 0.8)], "n": 1}}
    raw, _group, samples = apply_market_calibration(calibration, "match_winner", 0.5, min_samples=5)
    assert (raw, samples) == (0.5, 1)


def test_calibration_group_counts_handles_bad_entries() -> None:
    assert calibration_group_counts(None) == {}
    counts = calibration_group_counts(
        {"match_winner": "bad", "total_games": {"n": "bad"}, "set_total": {"n": 3}}
    )
    assert counts == {"total_games": 0, "set_total": 3}


def test_spec_for_method_respects_min_samples_and_bad_shrink_suffix() -> None:
    assert _spec_for_method("isotonic", [], 5) == {"breakpoints": []}
    entry = _spec_for_method("isotonic_shrunk_x", [(0.2, 0), (0.8, 1)], 0)
    assert entry["shrink"] == 0.0
    assert entry["breakpoints"]


def test_kelly_fraction_with_no_positive_odds_returns_zero() -> None:
    assert kelly_fraction(1.0, 0.6) == 0.0
    assert math.isfinite(kelly_fraction(2.0, 0.6))
