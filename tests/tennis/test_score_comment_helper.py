from pathlib import Path

from betdash.tennis.score import winner_side_with_source_fallback


def test_helper_uses_comment_and_source_order():
    # Retirement: parser cannot determine winner; fall back to source when safe.
    assert winner_side_with_source_fallback("6-4 3-2", "RET") is None
    assert winner_side_with_source_fallback("6-4 3-2", "RET", source="sackmann") == "left"
    assert winner_side_with_source_fallback("", "", source="sackmann") == "left"
    assert winner_side_with_source_fallback("", "", source="bookmaker") is None


def test_decision_paths_use_shared_helper():
    root = Path(__file__).resolve().parents[2] / "src" / "betdash"
    for name in ("models/trainer.py", "backtest/engine.py", "models/features.py"):
        text = (root / name).read_text(encoding="utf-8")
        assert "winner_side_with_source_fallback" in text
