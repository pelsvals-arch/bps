from __future__ import annotations

from datetime import datetime, timezone

from betdash.backtest.clv import backfill_clv, clv_report, compute_clv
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
