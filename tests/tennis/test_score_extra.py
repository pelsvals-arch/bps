from __future__ import annotations

from betdash.tennis.score import (
    parse_tennis_score,
    tennis_winner_side,
    winner_side_with_source_fallback,
)


def test_tennis_winner_side_parses_and_handles_garbage() -> None:
    assert tennis_winner_side("6-4 6-3") == "left"
    assert tennis_winner_side("4-6 3-6") == "right"
    assert tennis_winner_side("") is None


def test_winner_side_falls_back_to_winner_first_sources() -> None:
    assert winner_side_with_source_fallback("6-4 6-3") == "left"
    assert winner_side_with_source_fallback("", source="Sackmann") == "left"
    assert winner_side_with_source_fallback("", source="tennis-data") == "left"
    assert winner_side_with_source_fallback("", source="unknown") is None


def test_parse_tennis_score_marks_walkovers() -> None:
    score = parse_tennis_score("W/O")
    assert score is not None
    assert score.walkover is True
    assert score.completed is False


def test_parse_tennis_score_winner_side_from_set_counts() -> None:
    assert parse_tennis_score("6-4 6-3").winner_side == "left"  # type: ignore[union-attr]
    assert parse_tennis_score("4-6 3-6").winner_side == "right"  # type: ignore[union-attr]
    assert parse_tennis_score("6-4 6-7").winner_side is None  # type: ignore[union-attr]
