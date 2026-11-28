from pathlib import Path

from betdash.app import dashboard


def test_accuracy_screen_labels_paired_outcome_hit_rate():
    source = Path(dashboard.__file__).read_text(encoding="utf-8")
    lowered = source.casefold()
    assert 'st.metric("Hit rate"' not in source
    assert "paired-outcome" in lowered or "парных исходов" in lowered
