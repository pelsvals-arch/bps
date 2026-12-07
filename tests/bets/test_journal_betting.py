from __future__ import annotations

from datetime import datetime, timezone

import pytest

from betdash.bets.journal import BetJournal, wilson_lower_bound
from betdash.config import Settings
from betdash.db.repository import Repository


def _journal(tmp_path, **settings_kwargs) -> tuple[BetJournal, Repository]:
    repo = Repository(str(tmp_path / "betting.sqlite"))
    now = datetime.now(timezone.utc).isoformat()
    with repo.connection() as conn:
        conn.execute("UPDATE bankroll SET amount = ?, updated_at = ? WHERE id = 1", (1000.0, now))
        conn.execute(
            """
            INSERT INTO canonical_events(event_uid,sport,league,participant_ids,start_at,mapping_confidence,market_close_at)
            VALUES ('e1','tennis','ATP','["p1","p2"]',?,1.0,NULL)
            """,
            (now,),
        )
        conn.execute(
            """
            INSERT INTO predictions(prediction_id,event_uid,market,outcome,bookmaker,model_prob,
                                    market_prob,odds_decimal,clv,observed_at,created_at)
            VALUES ('p1','e1','match_winner','p1','pari',0.60,0.45,2.0,0.03,?,?)
            """,
            (now, now),
        )
        conn.commit()
    repo.adapter_health(
        bookmaker="pari",
        status="ok",
        last_success=datetime.now(timezone.utc),
        error_count=0,
        adapter_version="v1",
    )
    settings = Settings(**settings_kwargs)
    return BetJournal(repo, settings), repo


def test_recommend_uses_lower_confidence_bound_not_point_estimate(tmp_path):
    journal, _ = _journal(tmp_path)

    rec = journal.recommend(0.60, 2.0, market_prob=0.45, effective_samples=10_000)

    assert rec.accepted
    assert rec.model_prob_lower < rec.model_prob
    assert rec.stake == pytest.approx((rec.model_prob_lower * 2.0 - 1.0) * 0.25 * 1000.0)
    # Sizing from the point estimate would have staked more.
    assert rec.stake < (0.60 * 2.0 - 1.0) * 0.25 * 1000.0


def test_recommend_devigs_market_odds_before_measuring_edge(tmp_path):
    journal, _ = _journal(tmp_path)

    rec = journal.recommend(
        0.60, 2.0, market_odds={"p1": 2.2, "p2": 1.8}, outcome="p1", effective_samples=10_000
    )

    expected = (1 / 2.2) / (1 / 2.2 + 1 / 1.8)
    assert rec.market_prob == pytest.approx(expected)
    assert rec.edge == pytest.approx(rec.model_prob_lower - expected)


def test_recommend_rejects_edge_below_min_edge(tmp_path):
    journal, _ = _journal(tmp_path)

    rec = journal.recommend(0.52, 2.0, market_prob=0.50, effective_samples=10_000)

    assert not rec.accepted
    assert "edge_below_min_edge" in rec.reasons
    assert rec.stake == 0.0


def test_recommend_requires_a_devigged_market_probability(tmp_path):
    journal, _ = _journal(tmp_path)

    rec = journal.recommend(0.60, 2.0, effective_samples=10_000)

    assert not rec.accepted
    assert "market_prob_missing" in rec.reasons


def test_recommend_rejects_when_event_exposure_cap_is_hit(tmp_path):
    journal, repo = _journal(tmp_path)
    now = datetime.now(timezone.utc).isoformat()
    with repo.connection() as conn:
        conn.execute(
            """
            INSERT INTO bets(bet_id,prediction_id,event_uid,market,outcome,stake,odds_taken,placed_at)
            VALUES ('b-open','p1','e1','match_winner','p1',95.0,2.0,?)
            """,
            (now,),
        )
        conn.commit()

    rec = journal.recommend(0.60, 2.0, market_prob=0.45, effective_samples=10_000, event_uid="e1")

    assert not rec.accepted
    assert "max_event_exposure" in rec.reasons


def test_recommend_rejects_when_daily_exposure_cap_is_hit(tmp_path):
    journal, repo = _journal(tmp_path)
    now = datetime.now(timezone.utc).isoformat()
    with repo.connection() as conn:
        conn.execute(
            """
            INSERT INTO bets(bet_id,prediction_id,event_uid,market,outcome,stake,odds_taken,placed_at)
            VALUES ('b-today','p1','e-other','match_winner','p1',490.0,2.0,?)
            """,
            (now,),
        )
        conn.commit()

    rec = journal.recommend(
        0.60, 2.0, market_prob=0.45, effective_samples=10_000, event_uid="e-new"
    )

    assert not rec.accepted
    assert "max_daily_exposure" in rec.reasons


def test_recommend_for_prediction_uses_stored_market_probability(tmp_path):
    journal, _ = _journal(tmp_path)

    rec = journal.recommend_for_prediction("p1", effective_samples=10_000)

    assert rec.market_prob == pytest.approx(0.45)
    assert rec.odds_decimal == 2.0


def test_report_adds_roi_clv_hit_rate_and_drawdown(tmp_path):
    journal, repo = _journal(tmp_path)
    losing = journal.place("p1", stake=10.0, odds_taken=2.0)
    winning = journal.place("p1", stake=20.0, odds_taken=2.0)
    journal.settle(losing["bet_id"], won=False)
    journal.settle(winning["bet_id"], won=True)
    with repo.connection() as conn:
        conn.execute(
            "UPDATE bets SET settled_at = '2026-01-01T00:00:00+00:00' WHERE bet_id = ?",
            (losing["bet_id"],),
        )
        conn.execute(
            "UPDATE bets SET settled_at = '2026-01-02T00:00:00+00:00' WHERE bet_id = ?",
            (winning["bet_id"],),
        )
        conn.commit()

    report = journal.report()

    assert report["n_bets"] == 2
    assert report["wins"] == 1
    assert report["losses"] == 1
    assert report["hit_rate"] == pytest.approx(0.5)
    assert report["total_pnl"] == pytest.approx(10.0)
    assert report["roi"] == pytest.approx(10.0 / 30.0)
    assert report["max_drawdown"] == pytest.approx(30.0 / 1000.0)
    assert report["max_drawdown_amount"] == pytest.approx(30.0)
    assert report["avg_clv"] == pytest.approx(0.03)
    assert report["median_clv"] == pytest.approx(0.03)
    assert report["positive_clv_pct"] == pytest.approx(1.0)
    assert report["clv_n"] == 2


def test_wilson_lower_bound_shrinks_with_fewer_samples():
    small = wilson_lower_bound(0.6, 50)
    large = wilson_lower_bound(0.6, 5_000)

    assert 0.0 <= small < 0.6
    assert small < large < 0.6
    assert wilson_lower_bound(0.6, 0) == 0.0
