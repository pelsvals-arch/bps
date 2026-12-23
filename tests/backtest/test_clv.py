from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from betdash.backtest.clv import _pct, backfill_clv, clv_report, clv_split, compute_clv
from betdash.db.repository import Repository


def test_compute_clv_basic():
    # decision 2.0 (implied 0.5), closing 1.8 (implied 0.555...) -> positive CLV
    assert compute_clv(2.0, 1.8) > 0
    assert compute_clv(None, 1.8) is None
    assert compute_clv(1.0, 1.8) is None


def test_backfill_clv_and_report(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    now = datetime(2026, 1, 1, tzinfo=timezone.utc).isoformat()
    with repo.connection() as conn:
        conn.execute(
            "INSERT INTO canonical_events(event_uid,sport,league,participant_ids,start_at,mapping_confidence) VALUES ('e1','tennis','ATP','[\"a\",\"b\"]',?,1.0)",
            (now,),
        )
        conn.execute(
            "INSERT INTO predictions(prediction_id,event_uid,market,outcome,model_prob,odds_decimal,observed_at,created_at,line) VALUES ('p1','e1','match_winner','p1',0.6,2.0,?,?,NULL)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO closing_lines(event_uid,market,line,outcome,odds_closing,bookmaker,captured_at) VALUES ('e1','match_winner',NULL,'p1',1.8,'bk',?)",
            (now,),
        )
        conn.commit()
    filled = backfill_clv(repo)
    assert filled == 1
    report = clv_report(repo, min_samples=1)
    assert report["overall"]["n"] == 1
    assert report["overall"]["mean"] > 0
    assert "match_winner" in report["by_market"]


def _insert_prediction(conn, prediction_id, observed_at, clv, odds=2.0):
    conn.execute(
        """
        INSERT INTO predictions(
            prediction_id, event_uid, market, outcome, model_prob,
            odds_decimal, observed_at, created_at, clv
        ) VALUES (?, 'e1', 'match_winner', 'p1', 0.6, ?, ?, ?, ?)
        """,
        (prediction_id, odds, observed_at, observed_at, clv),
    )


def test_clv_report_days_filter(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    now = datetime.now(timezone.utc)
    with repo.connection() as conn:
        _insert_prediction(conn, "p-recent", now.isoformat(), 0.05)
        _insert_prediction(conn, "p-old", (now - timedelta(days=40)).isoformat(), -0.2)

    recent = clv_report(repo, min_samples=1, days=7)
    full = clv_report(repo, min_samples=1)

    assert recent["overall"]["n"] == 1
    assert recent["overall"]["mean"] == pytest.approx(0.05)
    assert full["overall"]["n"] == 2


def test_clv_report_buckets_by_decision_odds(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    now = datetime.now(timezone.utc).isoformat()
    with repo.connection() as conn:
        _insert_prediction(conn, "p-fav", now, 0.1, odds=1.4)
        _insert_prediction(conn, "p-dog", now, -0.1, odds=4.0)
        _insert_prediction(conn, "p-longshot", now, -0.2, odds=5.5)

    report = clv_report(repo, min_samples=1)

    assert set(report["by_odds_bucket"]) == {"1.01-1.50", "3.00-5.00", "5.00+"}


def test_clv_report_of_empty_repository_returns_empty_aggregates(tmp_path):
    repo = Repository(str(tmp_path / "empty.sqlite"))

    report = clv_report(repo, min_samples=1)

    assert report["overall"]["n"] == 0
    assert report["overall"]["mean"] is None
    assert report["by_market"] == {}
    assert report["by_odds_bucket"] == {}


def test_pct_of_empty_values_is_none():
    assert _pct([], 0.5) is None
    assert _pct([1.0, 3.0, 5.0], 0.5) == 3.0


def test_backfill_clv_is_idempotent(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    now = datetime(2026, 1, 1, tzinfo=timezone.utc).isoformat()
    with repo.connection() as conn:
        conn.execute(
            "INSERT INTO predictions(prediction_id,event_uid,market,outcome,model_prob,"
            "odds_decimal,observed_at,created_at) VALUES "
            "('p1','e1','match_winner','p1',0.6,2.0,?,?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO closing_lines(event_uid,market,line,outcome,odds_closing,bookmaker,"
            "captured_at) VALUES ('e1','match_winner',NULL,'p1',1.8,'bk',?)",
            (now,),
        )

    assert backfill_clv(repo) == 1
    # Unchanged closing prices are not rewritten on the next hourly pass.
    assert backfill_clv(repo) == 0
    with repo.connection() as conn:
        row = conn.execute(
            "SELECT closing_odds, clv FROM predictions WHERE prediction_id='p1'"
        ).fetchone()
    assert row["closing_odds"] == pytest.approx(1.8)
    assert row["clv"] == pytest.approx(compute_clv(2.0, 1.8))


def test_backfill_clv_recomputes_moved_closing_line(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    now = datetime(2026, 1, 1, tzinfo=timezone.utc).isoformat()
    with repo.connection() as conn:
        conn.execute(
            "INSERT INTO predictions(prediction_id,event_uid,market,outcome,model_prob,"
            "odds_decimal,observed_at,created_at) VALUES "
            "('p1','e1','match_winner','p1',0.6,2.0,?,?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO closing_lines(event_uid,market,line,outcome,odds_closing,bookmaker,"
            "captured_at) VALUES ('e1','match_winner',NULL,'p1',1.8,'bk',?)",
            (now,),
        )
        conn.commit()

    assert backfill_clv(repo) == 1
    with repo.connection() as conn:
        conn.execute(
            "UPDATE closing_lines SET odds_closing=1.9 "
            "WHERE event_uid='e1' AND market='match_winner' AND outcome='p1'"
        )
        conn.commit()

    assert backfill_clv(repo) == 1
    with repo.connection() as conn:
        row = conn.execute(
            "SELECT closing_odds, clv FROM predictions WHERE prediction_id='p1'"
        ).fetchone()
    assert row["closing_odds"] == pytest.approx(1.9)
    assert row["clv"] == pytest.approx(compute_clv(2.0, 1.9))


def test_backfill_clv_chunks_writes_without_losing_rows(tmp_path):
    repo = Repository(str(tmp_path / "b.sqlite"))
    now = datetime(2026, 1, 1, tzinfo=timezone.utc).isoformat()
    with repo.connection() as conn:
        for index in range(3):
            conn.execute(
                "INSERT INTO predictions(prediction_id,event_uid,market,outcome,model_prob,"
                "odds_decimal,observed_at,created_at) VALUES (?,?,?,?,?,?,?,?)",
                (f"p{index}", "e1", "match_winner", "p1", 0.6, 2.0, now, now),
            )
        conn.execute(
            "INSERT INTO closing_lines(event_uid,market,line,outcome,odds_closing,bookmaker,"
            "captured_at) VALUES ('e1','match_winner',NULL,'p1',1.8,'bk',?)",
            (now,),
        )
        conn.commit()

    assert backfill_clv(repo, chunk_size=1) == 3
    with repo.connection() as conn:
        filled = conn.execute("SELECT COUNT(*) FROM predictions WHERE clv IS NOT NULL").fetchone()[
            0
        ]
    assert filled == 3


def test_clv_split_with_fair_probs():
    # decision odds 2.0, fair prob at decision 0.52, fair prob at close 0.50
    # margin = 2.0*0.52 - 1 = 0.04
    # movement = 0.50/0.52 - 1 ~= -0.03846
    # total = 2.0*0.50 - 1 = 0.0
    out = clv_split(2.0, fair_prob_at_decision=0.52, fair_prob_at_close=0.50)
    assert out["margin"] == pytest.approx(0.04)
    assert out["movement"] == pytest.approx((0.50 / 0.52) - 1.0)
    assert out["clv"] == pytest.approx(0.0)
    assert (1.0 + out["margin"]) * (1.0 + out["movement"]) == pytest.approx(1.0 + out["clv"])


def test_clv_split_falls_back_to_closing_odds():
    out = clv_split(2.0, closing_odds=1.8)
    assert out["clv"] == pytest.approx(compute_clv(2.0, 1.8))
    assert out["margin"] is None
    assert out["movement"] is None


def test_clv_split_handles_missing_inputs():
    assert clv_split(None, closing_odds=1.8) == {"clv": None, "margin": None, "movement": None}
    out = clv_split(2.0, fair_prob_at_decision=1.5, fair_prob_at_close=0.5)
    # invalid fair_prob_at_decision is ignored
    assert out["margin"] is None
    assert out["movement"] is None
    assert out["clv"] == pytest.approx(0.0)


def test_clv_split_ignores_unparseable_fair_probs():
    out = clv_split(2.0, fair_prob_at_decision="bad", fair_prob_at_close=object(), closing_odds=1.8)
    assert out["margin"] is None
    assert out["movement"] is None
    assert out["clv"] == pytest.approx(compute_clv(2.0, 1.8))
