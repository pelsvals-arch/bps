
from betdash.tennis.evaluation import simulation_markets_report
from betdash.tennis.markets import ScoreAtom


def _dist() -> dict[ScoreAtom, float]:
    return {
        ((6, 4), (6, 3)): 0.45,
        ((7, 6), (6, 4)): 0.20,
        ((4, 6), (6, 4), (6, 3)): 0.15,
        ((3, 6), (4, 6)): 0.20,
    }


def test_simulation_markets_report_covers_all_core_markets():
    pair = {
        "distribution": _dist(),
        "actual": 1,
        "actual_score": "6-4 6-3",
        "observed_at": "2026-01-01T12:00:00+00:00",
    }

    report = simulation_markets_report([pair])

    assert report["samples"] == 1
    assert report["winner"]["brier"] is not None
    assert report["winner"]["log_loss"] is not None
    assert report["winner"]["samples"] == 1
    assert report["score"]["log_loss"] is not None
    assert report["score"]["samples"] == 1
    assert "total_games" in report["markets"]
    assert "game_handicap" in report["markets"]
    assert "total_sets" in report["markets"]
    assert "set_handicap" in report["markets"]
    assert "set1_game_handicap" in report["markets"]
    assert "set2_game_handicap" in report["markets"]
    assert report["markets"]["set1_game_handicap"]["samples"] == 1
    assert report["markets"]["set2_game_handicap"]["samples"] == 1


def test_simulation_markets_report_handles_missing_score():
    pair = {
        "distribution": _dist(),
        "actual": 1,
        "actual_score": "",
        "observed_at": "2026-01-01T12:00:00+00:00",
    }

    report = simulation_markets_report([pair])

    assert report["samples"] == 1
    assert report["winner"]["brier"] is not None
    assert report["winner"]["samples"] == 1
    assert report["score"]["log_loss"] is None
    assert report["score"]["samples"] == 0
