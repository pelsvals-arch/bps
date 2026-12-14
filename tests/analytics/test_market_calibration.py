from __future__ import annotations

import pytest

from betdash.analytics.calibration import (
    apply_market_calibration,
    calibration_group_counts,
    calibration_report,
    compare_calibration_methods,
    fit_market_calibration,
    fit_platt,
    market_group,
    migrate_calibration_checkpoint,
    predict_platt,
)


def test_market_group_maps_aliases_and_rejects_unknown():
    assert market_group("match_winner") == "match_winner"
    assert market_group("spread") == "game_handicap"
    assert market_group("set_game_handicap") == "set_handicap"
    assert market_group("map_winner") == ""
    assert market_group(None) == ""


def test_legacy_breakpoint_list_migrates_to_match_winner():
    legacy = [[0.0, 0.5, 0.4], (0.5, 1.0, 0.6)]

    migrated = migrate_calibration_checkpoint(legacy)

    assert set(migrated) == {"match_winner"}
    assert migrated["match_winner"]["breakpoints"] == [(0.0, 0.5, 0.4), (0.5, 1.0, 0.6)]
    assert migrated["match_winner"]["n"] is None


def test_new_checkpoint_format_round_trips_json_lists():
    migrated = migrate_calibration_checkpoint(
        {
            "match_winner": {"breakpoints": [[0.0, 0.5, 0.4]], "n": 120},
            "spread": {"breakpoints": [[0.0, 1.0, 0.55]], "n": 30},
        }
    )

    assert migrated["match_winner"] == {"breakpoints": [(0.0, 0.5, 0.4)], "n": 120}
    assert migrated["game_handicap"] == {"breakpoints": [(0.0, 1.0, 0.55)], "n": 30}


def test_small_n_keeps_identity_probability():
    pairs = [(0.9, 0), (0.1, 1)] * 10

    calibration = fit_market_calibration({"match_winner": pairs}, min_samples=100)
    prob, group, samples = apply_market_calibration(calibration, "match_winner", 0.9)

    assert calibration["match_winner"]["breakpoints"] == []
    assert calibration["match_winner"]["n"] == 20
    assert prob == 0.9
    assert group == "match_winner"
    assert samples == 20


def test_per_group_isotonic_is_monotonic():
    pairs = [(0.1, 0)] * 30 + [(0.4, 1)] * 30 + [(0.9, 1)] * 30

    calibration = fit_market_calibration({"match_winner": pairs}, min_samples=10)
    values = [block[2] for block in calibration["match_winner"]["breakpoints"]]

    assert values == sorted(values)
    assert calibration["match_winner"]["n"] == 90
    assert calibration_group_counts(calibration) == {"match_winner": 90}


def test_apply_uses_only_its_own_market_group():
    pairs = [(0.8, 0)] * 20 + [(0.2, 1)] * 20
    calibration = fit_market_calibration({"match_winner": pairs}, min_samples=5)

    calibrated, group, samples = apply_market_calibration(calibration, "match_winner", 0.8)
    untouched, other_group, other_samples = apply_market_calibration(
        calibration, "total_games", 0.8
    )

    assert calibrated < 0.8
    assert group == "match_winner"
    assert samples == 40
    assert untouched == 0.8
    assert other_group == "total_games"
    assert other_samples == 0


def test_legacy_migrated_curve_still_applies():
    calibration = migrate_calibration_checkpoint([[0.0, 1.0, 0.7]])

    prob, group, samples = apply_market_calibration(calibration, "match_winner", 0.3)

    assert prob == 0.7
    assert group == "match_winner"
    assert samples == 0


def test_ece_of_perfect_and_miscalibrated_sets():
    perfect = [(0.5, 0)] * 5 + [(0.5, 1)] * 5
    miscalibrated = [(0.9, 0)] * 10

    assert calibration_report(perfect)["ece"] < 0.05
    assert calibration_report(miscalibrated)["ece"] > 0.5


def test_platt_scaling_is_monotonic_and_pulls_overconfident_probs_down():
    pairs = [(0.8, 1)] * 20 + [(0.8, 0)] * 20 + [(0.2, 1)] * 5 + [(0.2, 0)] * 35

    model = fit_platt(pairs)
    assert model is not None
    low, high = predict_platt(model, [0.2, 0.8])

    assert 0.1 < low < high < 0.8
    assert predict_platt(model, [0.2])[0] <= predict_platt(model, [0.8])[0]


def test_platt_needs_both_classes():
    assert fit_platt([(0.4, 1), (0.6, 1)]) is None


def test_fit_market_calibration_supports_platt_and_shrunk_isotonic():
    pairs = [(0.9, 0)] * 60 + [(0.2, 1)] * 60

    platt = fit_market_calibration({"match_winner": pairs}, min_samples=100, method="platt")
    shrunk = fit_market_calibration(
        {"match_winner": pairs}, min_samples=100, method="isotonic_shrunk", shrink=0.25
    )

    assert "platt" in platt["match_winner"]
    calibrated, group, samples = apply_market_calibration(platt, "match_winner", 0.9)
    assert group == "match_winner"
    assert samples == 120
    assert calibrated < 0.9
    assert shrunk["match_winner"]["shrink"] == 0.25
    mixed, _, _ = apply_market_calibration(shrunk, "match_winner", 0.9)
    isotonic_only = 0.5  # both blocks merge to the base rate
    assert mixed == pytest.approx(0.75 * isotonic_only + 0.25 * 0.9)


def test_fit_market_calibration_uses_per_group_method():
    pairs = [(0.9, 0)] * 60 + [(0.2, 1)] * 60

    calibration = fit_market_calibration(
        {"match_winner": pairs, "total_games": pairs},
        min_samples=100,
        method_by_group={"match_winner": "platt"},
    )

    assert "platt" in calibration["match_winner"]
    assert "platt" not in calibration["total_games"]
    assert calibration["total_games"]["breakpoints"]


def test_compare_calibration_methods_without_folds_is_inconclusive():
    report = compare_calibration_methods([(0.5, 1)] * 20, min_samples=100)

    assert report["folds"] == []
    assert report["best"] is None
    assert report["clear"] is False
    assert report["reason"] == "insufficient pre-holdout samples"


def test_compare_calibration_methods_uses_expanding_time_folds():
    pairs = [(0.9, 0), (0.1, 1)] * 60

    report = compare_calibration_methods(pairs, min_samples=100, validation_size=5)

    assert report["folds"]
    assert all(fold["train"] >= 100 for fold in report["folds"])
    assert all(fold["validation"] <= 5 for fold in report["folds"])
    assert {"identity", "isotonic", "platt"} <= set(report["methods"])
    assert report["best"] in report["methods"]
