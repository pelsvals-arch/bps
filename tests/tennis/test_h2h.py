"""Tests for the Flashscore head-to-head summary and its probability blend."""

from __future__ import annotations

from betdash.tennis.h2h import h2h_adjusted_probability, h2h_summary_from_flashscore


def _match(
    match_id: str,
    home: str,
    away: str,
    home_score: int,
    away_score: int,
    when: str,
) -> dict[str, object]:
    return {
        "id": match_id,
        "home": {"name": home},
        "away": {"name": away},
        "home_score": home_score,
        "away_score": away_score,
        "start_time": when,
    }


def test_summary_counts_meetings_and_dedupes_repeated_sections() -> None:
    payload = {
        "sections": [
            {
                "name": "Head-to-head matches",
                "matches": [
                    _match("m1", "Alpha A.", "Beta B.", 2, 0, "2026-01-01"),
                    _match("m2", "Beta B.", "Alpha A.", 2, 1, "2026-03-01"),
                ],
            },
            {
                "name": "Head-to-head matches",
                "matches": [_match("m1", "Alpha A.", "Beta B.", 2, 0, "2026-01-01")],
            },
        ]
    }
    summary = h2h_summary_from_flashscore(payload, "Alpha A.", "Beta B.")
    assert (summary.matches, summary.p1_wins, summary.p2_wins) == (2, 1, 1)
    assert summary.last_meeting == "2026-03-01"
    assert summary.p1_win_rate == 0.5


def test_summary_ignores_meetings_of_other_players() -> None:
    payload = {
        "sections": [
            {
                "name": "Head-to-head matches",
                "matches": [_match("m1", "Gamma G.", "Delta D.", 2, 0, "2026-01-01")],
            }
        ]
    }
    summary = h2h_summary_from_flashscore(payload, "Alpha A.", "Beta B.")
    assert summary.matches == 0
    assert summary.p1_win_rate is None


def test_form_is_deduped_and_limited_to_recent_matches() -> None:
    payload = {
        "sections": [
            {
                "name": "Last matches: Alpha A.",
                "matches": [
                    {"id": "x", "result": "win", "date": "2026-01-01"},
                    {"id": "y", "result": "loss", "date": "2026-01-02"},
                    {"id": "z", "result": "win", "date": "2026-01-03"},
                ],
            },
            {
                "name": "Last matches: Alpha A.",
                "matches": [{"id": "x", "result": "win", "date": "2026-01-01"}],
            },
            {
                "name": "Last matches: Beta B.",
                "matches": [{"id": "q", "result": "loss", "date": "2026-01-01"}],
            },
        ]
    }
    summary = h2h_summary_from_flashscore(payload, "Alpha A.", "Beta B.", recent_limit=2)
    assert (summary.p1_form_wins, summary.p1_form_matches) == (1, 2)
    assert (summary.p2_form_wins, summary.p2_form_matches) == (0, 1)
    full = h2h_summary_from_flashscore(payload, "Alpha A.", "Beta B.")
    assert (full.p1_form_wins, full.p1_form_matches) == (2, 3)


def test_adjustment_is_identity_without_meetings() -> None:
    summary = h2h_summary_from_flashscore({"sections": []}, "Alpha A.", "Beta B.")
    assert h2h_adjusted_probability(0.63, summary) == 0.63


def test_adjustment_moves_toward_dominant_h2h_and_is_bounded() -> None:
    payload = {
        "sections": [
            {
                "name": "Head-to-head matches",
                "matches": [
                    _match(f"m{i}", "Alpha A.", "Beta B.", 2, 0, f"2026-0{i}-01")
                    for i in range(1, 5)
                ],
            }
        ]
    }
    summary = h2h_summary_from_flashscore(payload, "Alpha A.", "Beta B.")
    assert summary.p1_wins == 4
    adjusted = h2h_adjusted_probability(0.6, summary)
    assert 0.6 < adjusted < 0.62
    assert h2h_adjusted_probability(0.99, summary) <= 0.99
    assert h2h_adjusted_probability(0.6, summary, max_weight=0.0) == 0.6


def test_adjustment_lowers_probability_when_p2_dominates() -> None:
    payload = {
        "sections": [
            {
                "name": "Head-to-head matches",
                "matches": [
                    _match(f"m{i}", "Beta B.", "Alpha A.", 2, 0, f"2026-0{i}-01")
                    for i in range(1, 5)
                ],
            }
        ]
    }
    summary = h2h_summary_from_flashscore(payload, "Alpha A.", "Beta B.")
    assert summary.p2_wins == 4
    assert h2h_adjusted_probability(0.6, summary) < 0.6
