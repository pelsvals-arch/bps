from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

import pytest

from betdash.analytics.settled_metrics import _parse_dt, settled_prediction_report
from betdash.backtest.metrics import MIN_EDGE_SAMPLES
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
    assert report["roi"] is None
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


def test_missing_odds_keep_accuracy_rows_but_not_roi(tmp_path):
    db_path = tmp_path / "missing-odds.db"
    repo = Repository(str(db_path))
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT INTO canonical_events(event_uid,sport,league,participant_ids,start_at,mapping_confidence) VALUES(?,?,?,?,?,?)",
        ("e1", "tennis", "ATP", '["name:A","name:B"]', NOW, 1.0),
    )
    rows = [
        ("p1", "p1", 2.0, 0.7, 1, 0.1),
        ("p2", "p2", None, 0.4, 0, 0.2),
    ]
    for prediction_id, outcome, odds, prob, actual, clv in rows:
        conn.execute(
            "INSERT INTO predictions(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,observed_at,event_start_at) VALUES(?,?,?,?,?,?,?,?)",
            (prediction_id, "e1", "match_winner", outcome, prob, odds, NOW, NOW),
        )
        conn.execute(
            "INSERT INTO prediction_outcomes(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,actual,brier,log_loss,clv,settled_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (prediction_id, "e1", "match_winner", outcome, prob, odds, actual, 0.0, 0.0, clv, NOW),
        )
    conn.commit()
    conn.close()

    report = settled_prediction_report(repo)

    assert report["settled_count"] == 2
    assert report["sample_count"] == 2
    assert report["brier"] == pytest.approx(0.125)
    assert report["hit_rate"] == 1.0  # both thresholded predictions were correct
    assert report["clv"] == pytest.approx(0.15)
    assert report["clv_sample_count"] == 2
    assert report["roi"] == pytest.approx(1.0)
    assert report["priced_count"] == 1


def test_unpriced_rows_keep_unknown_odds_and_undefined_roi(tmp_path):
    repo = _seed(tmp_path / "unpriced.db", [(None, 0.4, 0, 0.2)])

    report = settled_prediction_report(repo)

    assert report["settled_count"] == 1
    assert report["priced_count"] == 0
    assert report["roi"] is None
    assert report["report"].predictions[0].odds_decimal is None
    assert report["brier"] == pytest.approx(0.16)


def test_edge_guard_uses_priced_count(tmp_path):
    db_path = tmp_path / "priced-guard.db"
    repo = Repository(str(db_path))
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT INTO canonical_events(event_uid,sport,league,participant_ids,start_at,mapping_confidence) VALUES(?,?,?,?,?,?)",
        ("e1", "tennis", "ATP", '["name:A","name:B"]', NOW, 1.0),
    )
    for index in range(31):
        prediction_id = f"p{index}"
        odds = 2.0 if index == 0 else None
        conn.execute(
            "INSERT INTO predictions(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,observed_at,event_start_at) VALUES(?,?,?,?,?,?,?,?)",
            (prediction_id, "e1", f"m{index}", "p1", 0.5, odds, NOW, NOW),
        )
        conn.execute(
            "INSERT INTO prediction_outcomes(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,actual,brier,log_loss,clv,settled_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (prediction_id, "e1", f"m{index}", "p1", 0.5, odds, 1, 0.0, 0.0, None, NOW),
        )
    conn.commit()
    conn.close()

    report = settled_prediction_report(repo)

    assert report["sample_count"] == 31
    assert report["priced_count"] == 1
    assert report["edge_report_allowed"] is False
    assert "edge_warning" in report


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
            (
                prediction_id,
                "e1",
                "match_winner",
                "p1",
                prob,
                odds,
                actual,
                0.0,
                0.0,
                clv,
                observed,
            ),
        )
    conn.commit()
    conn.close()

    report = settled_prediction_report(repo)

    assert report["settled_count"] == 1
    assert report["roi"] == pytest.approx(2.0)
    assert report["clv"] == pytest.approx(0.2)


def test_coverage_denominator_counts_prediction_events(tmp_path):
    db_path = tmp_path / "coverage.db"
    repo = Repository(str(db_path))
    conn = sqlite3.connect(str(db_path))
    for event_uid in ("e1", "e2"):
        conn.execute(
            "INSERT INTO canonical_events(event_uid,sport,league,participant_ids,start_at,mapping_confidence) VALUES(?,?,?,?,?,?)",
            (event_uid, "tennis", "ATP", '["name:A","name:B"]', NOW, 1.0),
        )
    conn.execute(
        "INSERT INTO predictions(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,observed_at,event_start_at) VALUES(?,?,?,?,?,?,?,?)",
        ("p1", "e1", "match_winner", "p1", 0.6, 2.0, NOW, NOW),
    )
    conn.execute(
        "INSERT INTO prediction_outcomes(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,actual,brier,log_loss,clv,settled_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        ("p1", "e1", "match_winner", "p1", 0.6, 2.0, 1, 0.0, 0.0, 0.1, NOW),
    )
    conn.commit()
    conn.close()

    report = settled_prediction_report(repo)

    assert report["n_events"] == 1
    assert report["coverage_settled"] == pytest.approx(1.0)


def test_recency_prefers_observed_at_over_settled_at(tmp_path):
    db_path = tmp_path / "recency.db"
    repo = Repository(str(db_path))
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT INTO canonical_events(event_uid,sport,league,participant_ids,start_at,mapping_confidence) VALUES(?,?,?,?,?,?)",
        ("e1", "tennis", "ATP", '["name:A","name:B"]', NOW, 1.0),
    )
    rows = [
        (
            "old_decision",
            "2026-11-28T10:00:00+00:00",
            "2026-11-28T12:00:00+00:00",
            2.0,
            0.5,
            1,
            0.1,
        ),
        (
            "new_decision",
            "2026-11-28T11:00:00+00:00",
            "2026-11-28T09:00:00+00:00",
            3.0,
            0.6,
            1,
            0.2,
        ),
    ]
    for prediction_id, observed, settled, odds, prob, actual, clv in rows:
        conn.execute(
            "INSERT INTO predictions(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,observed_at,event_start_at) VALUES(?,?,?,?,?,?,?,?)",
            (prediction_id, "e1", "match_winner", "p1", prob, odds, observed, NOW),
        )
        conn.execute(
            "INSERT INTO prediction_outcomes(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,actual,brier,log_loss,clv,settled_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (prediction_id, "e1", "match_winner", "p1", prob, odds, actual, 0.0, 0.0, clv, settled),
        )
    conn.commit()
    conn.close()

    report = settled_prediction_report(repo)

    assert report["settled_count"] == 1
    assert report["roi"] == pytest.approx(2.0)
    assert report["clv"] == pytest.approx(0.2)


def test_parse_dt_handles_none_datetime_and_garbage():
    aware = datetime(2026, 1, 2, tzinfo=timezone.utc)

    assert _parse_dt(None) is None
    assert _parse_dt(aware) == aware
    assert _parse_dt(datetime(2026, 1, 2)) == aware
    assert _parse_dt("garbage") is None


def test_rows_without_event_start_are_skipped(tmp_path):
    repo = _seed(tmp_path / "no-start.db", [(2.0, 0.5, 1, 0.1)])
    with repo._connect() as conn:
        conn.execute("UPDATE predictions SET event_start_at=NULL")
        conn.execute("DELETE FROM canonical_events")

    report = settled_prediction_report(repo)

    assert report["settled_count"] == 0
    assert report["coverage_settled"] == 0.0


def test_infinite_clv_is_ignored(tmp_path):
    repo = _seed(tmp_path / "clv.db", [(2.0, 0.5, 1, float("inf"))])

    report = settled_prediction_report(repo)

    assert report["clv_sample_count"] == 0


def test_edge_report_is_allowed_with_enough_priced_rows(tmp_path):
    db_path = tmp_path / "enough.db"
    repo = Repository(str(db_path))
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT INTO canonical_events(event_uid,sport,league,participant_ids,start_at,mapping_confidence) VALUES(?,?,?,?,?,?)",
        ("e1", "tennis", "ATP", '["name:A","name:B"]', NOW, 1.0),
    )
    for index in range(MIN_EDGE_SAMPLES):
        prediction_id = f"p{index}"
        conn.execute(
            "INSERT INTO predictions(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,observed_at,event_start_at) VALUES(?,?,?,?,?,?,?,?)",
            (prediction_id, "e1", f"m{index}", "p1", 0.5, 2.0, NOW, NOW),
        )
        conn.execute(
            "INSERT INTO prediction_outcomes(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,actual,brier,log_loss,clv,settled_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (prediction_id, "e1", f"m{index}", "p1", 0.5, 2.0, 1, 0.0, 0.0, None, NOW),
        )
    conn.commit()
    conn.close()

    report = settled_prediction_report(repo)

    assert report["priced_count"] == MIN_EDGE_SAMPLES
    assert report["edge_report_allowed"] is True
    assert "edge_warning" not in report
