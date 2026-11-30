import pytest

from betdash.tennis.evaluation import line_market_report


def test_line_market_report_groups_by_market_and_line():
    pairs = [
        {
            "market": "total_games",
            "line": 22.5,
            "distribution": {},
            "actual": 1,
            "market_probability": 0.5,
            "market_odds": 2.0,
            "observed_at": "2026-01-01T10:00:00+00:00",
        },
        {
            "market": "game_handicap",
            "line": -1.5,
            "distribution": {},
            "actual": 0,
            "market_probability": 0.4,
            "market_odds": 2.5,
            "observed_at": "2026-01-02T10:00:00+00:00",
        },
    ]
    report = line_market_report(pairs, "data-1", "model-1")
    assert report["total_games:22.5"]["denominator"] == 1
    assert report["game_handicap:-1.5"]["denominator"] == 1
    assert report["total_games:22.5"]["data_version"] == "data-1"
    assert report["total_games:22.5"]["model_version"] == "model-1"


def test_line_market_report_compares_model_with_market():
    pairs = [
        {
            "market": "match_winner",
            "line": None,
            "distribution": {((1, 0),): 0.6, ((0, 1),): 0.4},
            "actual": 1,
            "market_probability": 0.5,
            "market_odds": 2.0,
            "observed_at": "2026-01-01T10:00:00+00:00",
        }
    ]
    row = line_market_report(pairs)["match_winner:None"]
    assert row["result_brier"] == pytest.approx(0.16)
    assert row["market_brier"] == pytest.approx(0.25)
    assert row["delta_log_loss"] == pytest.approx(0.1823215568)
