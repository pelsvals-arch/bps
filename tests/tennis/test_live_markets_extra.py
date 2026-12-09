from __future__ import annotations

import pytest

from betdash.tennis.live_markets import (
    _distribution_summary,
    _point_pair,
    _point_winner,
    find_match,
    forecast_from_flashscore,
    games_from_point_by_point,
    serve_observations_from_point_by_point,
)


def test_point_pair_rejects_malformed_scores() -> None:
    assert _point_pair("15:30") == (1, 2)
    assert _point_pair("3:2") == (3, 2)
    assert _point_pair("bad") is None
    assert _point_pair("15:30:40") is None
    assert _point_pair("x:30") is None


def test_point_winner_handles_decreasing_scores_and_no_change() -> None:
    assert _point_winner((3, 0), (2, 0)) == 2
    assert _point_winner((0, 3), (0, 2)) == 1
    assert _point_winner((1, 1), (1, 1)) is None


def test_serve_observations_skips_unknown_server_and_bad_points() -> None:
    games = [
        {"server": "umpire", "points": [{"score": "15:0"}]},
        {"server": "home", "points": ["bad", {"score": "bad"}, {"score": "15:0"}]},
    ]
    assert serve_observations_from_point_by_point(games) == {1: (1, 1), 2: (0, 0)}


def test_games_from_point_by_point_prefers_sets_and_falls_back() -> None:
    assert games_from_point_by_point({"sets": ["bad", None]}) == []
    nested = {"sets": [{"games": [{"server": "home"}]}], "games": [{"server": "away"}]}
    assert games_from_point_by_point(nested) == [{"server": "home"}]
    top = [{"server": "home"}, "bad"]
    assert games_from_point_by_point({"games": top}) == [{"server": "home"}]


def test_find_match_walks_nested_lists() -> None:
    payload = {"groups": [[{"id": "A"}, [{"id": "B"}]]]}
    assert find_match(payload, "B") == {"id": "B"}
    assert find_match(payload, "missing") is None


def test_distribution_summary_handles_empty_distribution() -> None:
    assert _distribution_summary({}) == {
        "mean": None,
        "p10": None,
        "p50": None,
        "p90": None,
        "over": {},
    }


def test_distribution_summary_falls_back_to_last_value_for_nan_probabilities() -> None:
    # A NaN weight makes every cumulative comparison false, so quantiles fall
    # back to the largest value instead of returning None or crashing.
    summary = _distribution_summary({1: float("nan")})
    assert summary["p10"] == summary["p50"] == summary["p90"] == 1


def test_forecast_requires_live_periods() -> None:
    with pytest.raises(ValueError, match="no live periods"):
        forecast_from_flashscore({}, {}, 0.5)


def test_forecast_updates_first_server_from_point_by_point() -> None:
    match = {
        "home_score": 0,
        "away_score": 0,
        "periods": [{"home": 0, "away": 0}],
        "current_game": {"home_points": "0", "away_points": "0"},
    }
    point_by_point = {
        "games": [
            {
                "server": "home",
                "points": [{"score": "15:0"}, {"score": "30:0"}, {"score": "40:0"}],
            }
        ]
    }

    report = forecast_from_flashscore(match, point_by_point, 0.5)

    assert report["serve_observations"]["1"] == {"won": 3, "played": 3}
    assert report["serve_point_probability"]["p1"] > 0.62


def test_forecast_updates_second_server_from_point_by_point() -> None:
    match = {
        "home_score": 0,
        "away_score": 0,
        "periods": [{"home": 0, "away": 0}],
        "current_game": {"home_points": "0", "away_points": "0"},
    }
    point_by_point = {
        "games": [
            {
                "server": "away",
                "points": [{"score": "0:15"}, {"score": "0:30"}, {"score": "0:40"}],
            }
        ]
    }

    report = forecast_from_flashscore(match, point_by_point, 0.5)

    assert report["serve_observations"]["2"] == {"won": 3, "played": 3}
    assert report["serve_point_probability"]["p2"] > 0.62
