from datetime import datetime, timezone

import pytest

from betdash.bets.errors import RiskBlocked
from betdash.bets.journal import BetJournal
from betdash.db.repository import Repository


def _journal_with_prediction(tmp_path):
    repo = Repository(str(tmp_path / "journal.sqlite"))
    now = datetime.now(timezone.utc).isoformat()
    with repo.connection() as conn:
        conn.execute("UPDATE bankroll SET amount = ?, updated_at = ? WHERE id = 1", (100.0, now))
        conn.execute(
            """
            INSERT INTO predictions(
                prediction_id, event_uid, market, outcome, bookmaker,
                model_prob, odds_decimal, observed_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "p-1",
                "e-1",
                "match_winner",
                "p1",
                "pari",
                0.55,
                2.0,
                now,
                now,
            ),
        )
    return BetJournal(repo), repo


def test_journal_place_blocks_unknown_health_until_override(tmp_path):
    journal, _ = _journal_with_prediction(tmp_path)

    with pytest.raises(RiskBlocked):
        journal.place("p-1", stake=1.0, odds_taken=2.0)

    bet = journal.place("p-1", stake=1.0, odds_taken=2.0, risk_override=True, notes="manual")
    assert bet["risk_status"] == "skipped"
    assert "adapter_health_unknown" in (bet["notes"] or "")


def test_journal_place_records_allowed_risk_decision(tmp_path):
    journal, repo = _journal_with_prediction(tmp_path)
    repo.adapter_health(
        bookmaker="pari",
        status="ok",
        last_success=None,
        error_count=0,
        adapter_version="v1",
    )

    bet = journal.place("p-1", stake=1.0, odds_taken=2.0)

    assert bet["risk_status"] == "allowed"
    assert bet["risk_reasons"] == ("allowed",)


def test_journal_place_kill_switch_is_not_overridable(tmp_path):
    journal, repo = _journal_with_prediction(tmp_path)
    repo.adapter_health(
        bookmaker="pari",
        status="error",
        last_success=None,
        error_count=3,
        adapter_version="v1",
    )

    with pytest.raises(RiskBlocked):
        journal.place("p-1", stake=1.0, odds_taken=2.0, risk_override=True)
