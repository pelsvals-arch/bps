from datetime import datetime, timezone

import pytest

from betdash.analytics.edge import model_edge


def test_model_edge_uses_devigged_market_probability():
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    result = model_edge(0.62, 0.50, 0.56, 2, now, now=now, max_age_sec=3600)
    assert result.status == "ok"
    assert result.model_edge == pytest.approx(0.06)
    assert result.market_prob == pytest.approx(0.56)
    assert result.max_odds == pytest.approx(2.0)


def test_low_coverage_has_no_numeric_edge():
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    result = model_edge(0.62, 0.50, 0.56, 1, now, now=now)
    assert result.status == "low_coverage"
    assert result.model_edge is None
    assert result.coverage == 1


def test_stale_snapshot_has_no_numeric_edge():
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    observed = datetime(2026, 1, 1, 11, 0, tzinfo=timezone.utc)
    result = model_edge(0.62, 0.50, 0.56, 2, observed, now=now, max_age_sec=3600)
    assert result.status == "stale"
    assert result.model_edge is None
    assert result.freshness_sec == pytest.approx(3600.0)


def test_missing_market_prob_is_no_market():
    result = model_edge(0.62, 0.50, None, 2)
    assert result.status == "no_market"
    assert result.model_edge is None
    assert result.market_prob is None
    assert result.max_odds == pytest.approx(2.0)


def test_missing_model_prob_is_no_model():
    result = model_edge(None, 0.50, 0.56, 2)
    assert result.status == "no_model"
    assert result.model_edge is None
