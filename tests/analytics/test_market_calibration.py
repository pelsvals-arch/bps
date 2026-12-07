from __future__ import annotations

from betdash.analytics.calibration import (
    apply_market_calibration,
    calibration_group_counts,
    calibration_report,
    fit_market_calibration,
    market_group,
    migrate_calibration_checkpoint,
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
