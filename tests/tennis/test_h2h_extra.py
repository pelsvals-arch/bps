from __future__ import annotations

from betdash.tennis.h2h import H2HSummary, _side_winner, h2h_summary_from_flashscore


def test_side_winner_rejects_non_numeric_ties_and_missing_scores() -> None:
    assert _side_winner({"home_score": "x", "away_score": 1}) is None
    assert _side_winner({"home_score": None, "away_score": None}) is None
    assert _side_winner({"home_score": 1, "away_score": 1}) is None
    assert _side_winner({"home_score": 2, "away_score": 0}) == "home"
    assert _side_winner({"home_score": 0, "away_score": 2}) == "away"


def test_summary_as_dict_exposes_properties() -> None:
    summary = H2HSummary(player1="A", player2="B", matches=2, p1_wins=1, p2_wins=1)
    data = summary.as_dict()
    assert data["player1"] == "A"
    assert data["matches"] == 2
    assert data["p1_win_rate"] == 0.5
    assert data["p1_shrunk_win_rate"] == 0.5


def test_summary_tolerates_malformed_sections_and_entries() -> None:
    payload = {
        "sections": [
            "bad-section",
            {"name": "Unrelated", "matches": []},
            {"name": "Head-to-head matches", "matches": "not-a-list"},
            {
                "name": "Head-to-head matches",
                "matches": [
                    None,
                    {"home_score": 1},
                    {"id": "tie", "home_score": 1, "away_score": 1},
                    {"id": "bad", "home_score": "x", "away_score": 0},
                ],
            },
            {
                "name": "Last matches: A",
                "matches": [
                    None,
                    {"result": "win"},
                    {"id": "draw", "result": "draw"},
                    {"id": "f1", "result": "win", "start_time": "2024-05-01"},
                ],
            },
            {"name": "Last matches: Unknown", "matches": [{"id": "f2", "result": "win"}]},
        ]
    }

    summary = h2h_summary_from_flashscore(payload, "A", "B")

    assert summary.matches == 0
    assert summary.p1_form_matches == 1
    assert summary.p1_form_wins == 1
    assert summary.p2_form_matches == 0


def test_summary_without_sections_list_is_empty() -> None:
    summary = h2h_summary_from_flashscore({"sections": "nope"}, "A", "B")
    assert summary.matches == 0
    assert summary.p1_form_matches == 0
