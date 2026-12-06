from __future__ import annotations

from datetime import datetime, timezone

import pytest

from betdash.bets.errors import RiskBlocked
from betdash.bets.journal import BetJournal
from betdash.db.repository import Repository


def _setup(tmp_path, *, with_health=True, health_status="ok"):
    repo = Repository(str(tmp_path / "j.sqlite"))
    now = datetime.now(timezone.utc).isoformat()
    with repo.connection() as conn:
        conn.execute("UPDATE bankroll SET amount=?, updated_at=? WHERE id=1", (100.0, now))
        conn.execute(
            """
            INSERT INTO canonical_events(event_uid,sport,league,participant_ids,start_at,mapping_confidence,market_close_at)
            VALUES ('e1','tennis','ATP','["p1","p2"]',?,1.0,NULL)
            """,
            (now,),
        )
        conn.execute(
            """
            INSERT INTO predictions(prediction_id,event_uid,market,outcome,bookmaker,model_prob,odds_decimal,observed_at,created_at)
            VALUES ('p1','e1','match_winner','p1','pari',0.6,2.0,?,?)
            """,
            (now, now),
        )
        conn.commit()
    if with_health:
        repo.adapter_health(
            bookmaker="pari",
            status=health_status,
            last_success=now,
            error_count=0,
            adapter_version="v1",
        )
    return BetJournal(repo), repo


def test_bankroll_set_get_and_alias(tmp_path):
    journal, _ = _setup(tmp_path)
    assert journal.current_bankroll() == 100.0
    journal.set_bankroll(250.0)
    assert journal.current_bankroll() == 250.0
    journal._set_bankroll(150.0)
    assert journal.current_bankroll() == 150.0
    with pytest.raises(ValueError):
        journal.set_bankroll(-1)


def test_place_settle_and_report(tmp_path):
    journal, _ = _setup(tmp_path)
    bet = journal.place("p1", stake=10.0, odds_taken=2.0)
    assert bet["bankroll_before"] == 100.0
    assert bet["bankroll_after"] == 90.0
    assert journal.current_bankroll() == 90.0

    opens = journal.open_positions()
    assert len(opens) == 1
    assert opens[0]["bet_id"] == bet["bet_id"]

    settled = journal.settle(bet["bet_id"], won=True)
    assert settled["pnl"] == pytest.approx(10.0)
    # bankroll: 100 - 10(stake) + 20(payout) = 110
    assert journal.current_bankroll() == 110.0

    report = journal.report()
    assert report["n_bets"] == 1
    assert report["wins"] == 1
    assert report["total_pnl"] == pytest.approx(10.0)


def test_place_validations_and_missing_prediction(tmp_path):
    journal, _ = _setup(tmp_path)
    with pytest.raises(ValueError):
        journal.place("p1", stake=0, odds_taken=2.0)
    with pytest.raises(ValueError):
        journal.place("p1", stake=10, odds_taken=1.0)
    with pytest.raises(ValueError):
        journal.place("missing", stake=10, odds_taken=2.0)
    with pytest.raises(ValueError):
        journal.place("p1", stake=999, odds_taken=2.0)


def test_settle_errors(tmp_path):
    journal, _ = _setup(tmp_path)
    bet = journal.place("p1", stake=10.0, odds_taken=2.0)
    with pytest.raises(ValueError):
        journal.settle("nope", won=True)
    journal.settle(bet["bet_id"], won=False, notes="lost")
    with pytest.raises(ValueError):
        journal.settle(bet["bet_id"], won=False)


def test_report_empty(tmp_path):
    journal, _ = _setup(tmp_path)
    report = journal.report()
    assert report["n_bets"] == 0
    assert report["bankroll"] == 100.0


def test_place_blocked_without_override(tmp_path):
    journal, _ = _setup(tmp_path, with_health=False)
    with pytest.raises(RiskBlocked):
        journal.place("p1", stake=10.0, odds_taken=2.0)
