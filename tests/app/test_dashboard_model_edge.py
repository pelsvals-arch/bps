from datetime import datetime, timezone
from types import SimpleNamespace

from betdash.app.dashboard import StreamlitRuntime
from betdash.config import Settings
from betdash.db.repository import Repository, Snapshot


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def test_opportunity_feed_prefers_model_edge_when_available(tmp_path):
    db = tmp_path / "db.sqlite"
    repo = Repository(str(db))
    repo.upsert_canonical_event(
        SimpleNamespace(
            event_uid="e1",
            sport="tennis",
            league="L",
            participant_ids=("a", "b"),
            start_at=datetime(2030, 1, 2, tzinfo=timezone.utc),
            mapping_confidence=1.0,
        ),
        market_close_at=None,
    )
    now = datetime.now(timezone.utc)
    for book in ("b1", "b2"):
        repo.save_snapshots(
            [
                Snapshot("e1", book, "match_winner", "p1", 1.8, now, "s", "v1", False, None, None),
                Snapshot("e1", book, "match_winner", "p2", 2.0, now, "s", "v1", False, None, None),
            ]
        )
    with repo.connection() as conn:
        conn.execute(
            """
            INSERT INTO predictions (
                prediction_id, model_run_id, event_uid, market, outcome,
                model_prob, odds_decimal, observed_at, created_at,
                raw_model_prob, market_prob, market_coverage, market_observed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "p-model",
                "r1",
                "e1",
                "match_winner",
                "p1",
                0.58,
                1.8,
                now.isoformat(),
                now.isoformat(),
                0.62,
                0.56,
                2,
                now.isoformat(),
            ),
        )

    rt = StreamlitRuntime(settings=Settings(db_path=str(db)))
    row = [
        r for r in rt.opportunity_feed() if r["event_uid"] == "e1" and r["pick_outcome"] == "p1"
    ][0]
    assert row["model_prob"] == 0.62
    assert row["model_edge_%"] == 6.0
    assert row["edge_status"] == "ok"
    assert row["edge_%"] is not None
