import pytest

from betdash.analytics.market_metrics import movement_delta


def test_movement_delta():
    result = movement_delta(2.0, 2.2)
    assert result["abs"] == pytest.approx(0.2)
    assert result["pct"] == pytest.approx(0.1)
    assert movement_delta(2.0, 2.0) == {"abs": 0.0, "pct": 0.0}
    assert movement_delta(None, 2.0) == {"abs": None, "pct": None}
