from __future__ import annotations

from datetime import datetime, timezone

from betdash.tennis.evaluation import (
    _set_game_diff,
    _sort_key,
    line_market_report,
    simulation_markets_report,
)


def test_sort_key_treats_naive_timestamps_as_utc() -> None:
    naive = _sort_key({"observed_at": "2026-01-01T12:00:00"})
    aware = _sort_key({"observed_at": "2026-01-01T12:00:00+00:00"})
    assert naive == aware
    assert naive == (0, datetime(2026, 1, 1, 12, tzinfo=timezone.utc).timestamp())


def test_set_game_diff_out_of_range_is_none() -> None:
    assert _set_game_diff(((6, 4),), 5) is None
    assert _set_game_diff(((6, 4),), 0) == 2


def test_simulation_report_skips_empty_distributions() -> None:
    report = simulation_markets_report([{"distribution": {}}])
    assert report["samples"] == 1
    assert report["winner"]["samples"] == 0


def test_simulation_report_skips_short_atoms_for_second_set_handicap() -> None:
    pair = {
        "distribution": {((6, 4),): 0.7, ((4, 6),): 0.3},
        "actual_score": "6-4",
        "observed_at": "2026-01-01T12:00:00+00:00",
    }
    report = simulation_markets_report([pair])
    assert report["samples"] == 1


def test_line_market_report_skips_certain_winner_probabilities() -> None:
    pair = {
        "distribution": {((6, 4), (6, 3)): 1.0},
        "market_probability": 0.6,
        "actual": 1,
    }
    report = line_market_report([pair])
    ((key, metrics),) = report.items()
    assert key == "match_winner:None"
    assert metrics["market_brier"] is None
