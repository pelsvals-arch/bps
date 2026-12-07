from __future__ import annotations

from betdash.tennis.live import LiveState
from betdash.tennis.live_markets import (
    find_match,
    forecast_from_flashscore,
    games_from_point_by_point,
    market_report,
    serve_observations_from_point_by_point,
)


def _state(**overrides: object) -> LiveState:
    values: dict[str, object] = {
        "sets_p1": 0,
        "sets_p2": 0,
        "games_p1": 0,
        "games_p2": 0,
        "points_p1": 0,
        "points_p2": 0,
    }
    values.update(overrides)
    return LiveState(**values)  # type: ignore[arg-type]


def test_serve_observations_counts_server_points():
    games = [
        {"server": "home", "points": [{"score": "15:0"}, {"score": "30:0"}, {"score": "40:0"}]},
        {"server": "away", "points": [{"score": "0:15"}]},
    ]
    assert serve_observations_from_point_by_point(games) == {1: (3, 3), 2: (1, 1)}


def test_serve_observations_handles_advantage_scores():
    games = [
        {
            "server": "home",
            "points": [
                {"score": "15:0"},
                {"score": "30:0"},
                {"score": "40:0"},
                {"score": "40:15"},
                {"score": "40:30"},
                {"score": "40:40"},
                {"score": "AD:40"},
                {"score": "40:40"},
            ],
        }
    ]
    # Home won the AD point; away won the point that returned to 40:40.
    assert serve_observations_from_point_by_point(games)[1] == (4, 8)


def test_games_from_point_by_point_flattens_sets():
    payload = {"sets": [{"games": [{"server": "home"}]}, {"games": [{"server": "away"}]}]}
    assert [game["server"] for game in games_from_point_by_point(payload)] == ["home", "away"]


def test_find_match_walks_nested_payloads():
    payload = {"competitions": [{"matches": [{"id": "abc", "periods": []}]}]}
    assert find_match(payload, "abc") == {"id": "abc", "periods": []}
    assert find_match(payload, "missing") is None


def test_market_report_has_all_markets_and_probabilities():
    report = market_report(_state(), 0.62, 0.62)
    markets = report["markets"]
    assert set(markets) == {
        "match_winner",
        "set_winner",
        "set_total_games",
        "match_total_games",
        "game_handicap",
    }
    assert markets["match_winner"]["p1"] == 0.5
    assert markets["set_winner"]["p1"] == 0.5
    for key in ("set_total_games", "match_total_games", "game_handicap"):
        over = markets[key]["over"]
        assert over
        assert all(0.0 <= probability <= 1.0 for probability in over.values())


def test_market_report_leading_player_has_higher_win_probability():
    report = market_report(_state(sets_p1=1, games_p1=3, games_p2=2), 0.62, 0.62)
    assert report["markets"]["match_winner"]["p1"] > 0.5


def test_forecast_from_flashscore_updates_serve_from_points():
    match = {
        "home_score": 0,
        "away_score": 0,
        "periods": [{"home": 0, "away": 0}],
        "current_game": {"home_points": "0", "away_points": "0"},
    }
    point_by_point = {
        "sets": [
            {
                "games": [
                    {
                        "server": "home",
                        "points": [{"score": "15:0"}, {"score": "30:0"}, {"score": "40:0"}],
                    }
                ]
            }
        ]
    }
    report = forecast_from_flashscore(match, point_by_point, 0.5)
    assert report["serve_observations"]["1"] == {"won": 3, "played": 3}
    assert report["serve_point_probability"]["p1"] > 0.62
