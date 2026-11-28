from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest

from betdash.analytics.settled_metrics import settled_prediction_report
from betdash.db.repository import Repository

NOW = datetime(2026, 11, 28, 12, tzinfo=timezone.utc).isoformat()


def _seed(db_path, rows):
    repo = Repository(str(db_path))
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT INTO canonical_events(event_uid,sport,league,participant_ids,start_at,mapping_confidence) VALUES(?,?,?,?,?,?)",
        ("e1", "tennis", "ATP", '["name:A","name:B"]', NOW, 1.0),
    )
    for index, row in enumerate(rows):
        prediction_id = f"p{index}"
        odds, model_prob, actual, clv = row
        conn.execute(
            "INSERT INTO predictions(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,observed_at,event_start_at) VALUES(?,?,?,?,?,?,?,?)",
            (
                prediction_id,
                "e1",
                "match_winner",
                "p1",
                model_prob,
                odds,
                NOW,
                NOW,
            ),
        )
        conn.execute(
            "INSERT INTO prediction_outcomes(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,actual,brier,log_loss,clv,settled_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                prediction_id,
                "e1",
                "match_winner",
                "p1",
                model_prob,
                odds,
                actual,
                0.0,
                0.0,
                clv,
                NOW,
            ),
        )
    conn.commit()
    conn.close()
    return repo


def test_empty_database_returns_guarded_report(tmp_path):
    repo = Repository(str(tmp_path / "empty.db"))

    report = settled_prediction_report(repo)

    assert report["settled_count"] == 0
    assert report["roi"] == 0.0
    assert report["edge_report_allowed"] is False
    assert "edge_warning" in report
    assert report["source"] == "settled_predictions_not_oof"
    assert report["report"].predictions == []


def test_known_metrics_come_from_settled_rows(tmp_path):
    repo = _seed(
        tmp_path / "known.db",
        [
            (2.0, 0.5, 1, 0.1),
            (2.0, 0.5, 0, None),
            (3.0, 0.6, 1, 0.2),
        ],
    )

    report = settled_prediction_report(repo)

    assert report["settled_count"] == 1
    assert report["n_rows"] == 3
    assert report["n_events"] == 1
    assert report["coverage_settled"] == pytest.approx(1.0)
    assert report["roi"] == pytest.approx(2.0)
    assert report["brier"] == pytest.approx(0.16)
    assert report["clv"] == pytest.approx(0.2)
    assert report["clv_sample_count"] == 1
    assert len(report["report"].predictions) == 1


def test_missing_odds_are_skipped(tmp_path):
    repo = _seed(tmp_path / "missing-odds.db", [(None, 0.5, 1, 0.1)])

    report = settled_prediction_report(repo)

    assert report["settled_count"] == 0
    assert report["report"].predictions == []


def test_small_sample_guard_is_exposed(tmp_path):
    repo = _seed(tmp_path / "small.db", [(2.0, 0.5, 1, 0.1)])

    report = settled_prediction_report(repo)

    assert report["sample_count"] == 1
    assert report["edge_report_allowed"] is False
    assert "edge_warning" in report


def test_latest_duplicate_uses_timestamp_not_prediction_id(tmp_path):
    db_path = tmp_path / "uuid.db"
    repo = Repository(str(db_path))
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT INTO canonical_events(event_uid,sport,league,participant_ids,start_at,mapping_confidence) VALUES(?,?,?,?,?,?)",
        ("e1", "tennis", "ATP", '["name:A","name:B"]', NOW, 1.0),
    )
    rows = [
        ("zzzz", "2026-11-28T10:00:00+00:00", 2.0, 0.5, 1, 0.1),
        ("aaaa", "2026-11-28T11:00:00+00:00", 3.0, 0.6, 1, 0.2),
    ]
    for prediction_id, observed, odds, prob, actual, clv in rows:
        conn.execute(
            "INSERT INTO predictions(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,observed_at,event_start_at) VALUES(?,?,?,?,?,?,?,?)",
            (prediction_id, "e1", "match_winner", "p1", prob, odds, observed, NOW),
        )
        conn.execute(
            "INSERT INTO prediction_outcomes(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,actual,brier,log_loss,clv,settled_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (prediction_id, "e1", "match_winner", "p1", prob, odds, actual, 0.0, 0.0, clv, observed),
        )
    conn.commit()
    conn.close()

    report = settled_prediction_report(repo)

    assert report["settled_count"] == 1
    assert report["roi"] == pytest.approx(2.0)
    assert report["clv"] == pytest.approx(0.2)
