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


def test_model_edge_ignores_unparseable_implied_prob():
    result = model_edge(0.62, "bad", 0.56, 2)

    assert result.max_odds is None


def test_model_edge_reconciles_mixed_timezone_awareness():
    aware_now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    observed_aware = datetime(2026, 1, 1, 11, 0, tzinfo=timezone.utc)
    naive_now = datetime(2026, 1, 1, 12, 0)
    observed_naive = datetime(2026, 1, 1, 11, 0)

    first = model_edge(0.62, 0.50, 0.56, 2, observed_naive, now=aware_now, max_age_sec=10**9)
    second = model_edge(0.62, 0.50, 0.56, 2, observed_aware, now=naive_now, max_age_sec=10**9)

    assert first.freshness_sec == pytest.approx(3600.0)
    assert second.freshness_sec == pytest.approx(3600.0)


def test_model_edge_without_observed_at_is_ok():
    result = model_edge(0.62, 0.50, 0.56, 2)

    assert result.status == "ok"
    assert result.freshness_sec is None


def test_parse_dt_rejects_missing_and_unparseable_values():
    from betdash.analytics.edge import _parse_dt

    assert _parse_dt(None) is None
    assert _parse_dt("garbage") is None
    assert _parse_dt("2026-01-01T10:00:00Z") == datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)


def test_prediction_edge_lookup_keeps_newest_row_per_key(tmp_path):
    from betdash.analytics.edge import prediction_edge_lookup
    from betdash.db.repository import Repository, init_db

    db = tmp_path / "edge.db"
    init_db(str(db))
    repo = Repository(str(db))
    with repo._connect() as conn:
        for prediction_id, event_uid, odds, observed in (
            ("p-new", "e1", 2.0, "2026-01-02T10:00:00Z"),
            ("p-old", "e1", 4.0, "2026-01-01T10:00:00Z"),
            ("p-bad", "e2", "bad", "2026-01-02T10:00:00Z"),
        ):
            conn.execute(
                "INSERT INTO predictions (prediction_id,event_uid,market,outcome,model_prob,"
                "raw_model_prob,market_prob,market_coverage,market_observed_at,odds_decimal,"
                "observed_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    prediction_id,
                    event_uid,
                    "match_winner",
                    "p1",
                    0.6,
                    0.6,
                    0.5,
                    2,
                    observed,
                    odds,
                    observed,
                ),
            )

    lookup = prediction_edge_lookup(repo)

    assert len(lookup) == 2
    assert lookup[("e1", "match_winner", None, "p1")].max_odds == pytest.approx(2.0)
    assert lookup[("e2", "match_winner", None, "p1")].max_odds is None
