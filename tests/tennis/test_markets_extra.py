from __future__ import annotations

import pytest

from betdash.tennis.markets import (
    _atom_score,
    _canonical_score,
    _handicap_outcome,
    _outcomes_for,
    _resolve_outcome,
    resolve_tennis_market,
)


def test_outcomes_for_rejects_unsupported_market() -> None:
    with pytest.raises(ValueError, match="unsupported tennis market"):
        _outcomes_for("mystery")


def test_canonical_score_rejects_unknown_participant_side() -> None:
    with pytest.raises(ValueError, match="unsupported participant side"):
        _canonical_score(_atom_score(((6, 4), (6, 3))), "referee")


def test_handicap_outcome_is_push_on_an_exact_integer_line() -> None:
    assert _handicap_outcome(3, 3.0) == "push"
    assert _handicap_outcome(3, 2.5) == "p1"
    assert _handicap_outcome(3, 3.5) == "p2"


def test_resolve_outcome_rejects_unknown_market_and_missing_line() -> None:
    score = _atom_score(((6, 4), (6, 3)))
    with pytest.raises(ValueError, match="unsupported tennis market"):
        _resolve_outcome("mystery", None, score, None)
    with pytest.raises(ValueError, match="requires a line"):
        _resolve_outcome("total_games", None, score, None)


def test_resolve_outcome_covers_set_handicap_and_out_of_range_set_index() -> None:
    score = _atom_score(((6, 4), (6, 3)))
    assert _resolve_outcome("set_handicap", 1.5, score, None) == "p1"
    assert _resolve_outcome("set_game_handicap", 1.5, score, 5) == "push"


def test_resolve_outcome_combined_market_push_branches() -> None:
    tied = _atom_score(((7, 6), (6, 7)))
    assert _resolve_outcome("winner_plus_total", 10.5, tied, None) == "push"

    decided = _atom_score(((6, 4), (6, 3)))
    assert _resolve_outcome("winner_plus_total", 19.0, decided, None) == "push"
    assert _resolve_outcome("winner_plus_total", 18.5, decided, None) == "p1_over"


def test_resolve_market_returns_zero_when_push_was_requested_but_market_decided() -> None:
    score = _atom_score(((6, 4), (6, 3)))
    assert resolve_tennis_market("match_winner", None, "push", score, "p1") == 0.0
    assert resolve_tennis_market("match_winner", None, "p1", score, "p1") == 1.0
    assert resolve_tennis_market("match_winner", None, "p1", score, "p2") == 0.0
