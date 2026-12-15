import json

from betdash.analytics.prediction_outcomes import backfill_prediction_outcomes
from betdash.db.repository import Repository, init_db


def test_prediction_outcomes_uses_comment_and_source(tmp_path):
    db = tmp_path / "outcomes.db"
    init_db(str(db))
    repo = Repository(str(db))
    with repo.connection() as conn:
        conn.execute(
            "INSERT INTO canonical_events (event_uid,sport,league,participant_ids,start_at,mapping_confidence) "
            "VALUES (?,?,?,?,?,?)",
            (
                "e1",
                "tennis",
                "ATP",
                json.dumps(["name:Novak Djokovic", "name:Carlos Alcaraz"]),
                "2026-01-02T10:00:00Z",
                1.0,
            ),
        )
        conn.execute(
            "INSERT INTO predictions (prediction_id,event_uid,market,outcome,model_prob,observed_at) "
            "VALUES (?,?,?,?,?,?)",
            ("p1", "e1", "match_winner", "p2", 0.6, "2026-01-02T09:00:00Z"),
        )
        conn.execute(
            "INSERT INTO results (event_uid,participant_a,participant_b,score,league,event_date,source,comment) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (
                "e1",
                "Novak Djokovic",
                "Carlos Alcaraz",
                "",
                "ATP",
                "2026-01-02",
                "tennis-data",
                "walkover",
            ),
        )

    report = backfill_prediction_outcomes(repo)
    assert report["settled"] == 1
    with repo.connection() as conn:
        row = conn.execute(
            "SELECT actual FROM prediction_outcomes WHERE prediction_id='p1'"
        ).fetchone()
    # participant_a is Novak (canonical p1); walkover => left/p1 won, so p2 lost.
    assert row["actual"] == 0
