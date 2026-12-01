from __future__ import annotations

from datetime import datetime, timedelta, timezone

from betdash.analytics.prediction_outcomes import backfill_prediction_outcomes, prediction_outcomes
from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.models.baseline import EloRating, GlickoRating
from betdash.models.trainer import Trainer
from betdash.normalize.models import CanonicalEvent
from betdash.results.ingest import ingest_tennis_results_report


def test_today_match_prediction_is_settled_after_result_ingest(tmp_path, monkeypatch):
    repo = Repository(str(tmp_path / "today.db"))
    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    event = CanonicalEvent(
        event_uid="today-match",
        sport="tennis",
        league="ATP",
        participant_ids=("Alcaraz C.", "Djokovic N."),
        start_at=now + timedelta(hours=2),
        mapping_confidence=1.0,
    )
    repo.upsert_canonical_event(event)
    monkeypatch.setattr(
        "betdash.models.trainer.build_features",
        lambda event, repo, **kwargs: {"p1_srv_win": 0.62, "p2_srv_win": 0.58},
    )

    trainer = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    preds = trainer._generate_predictions(
        "today-run",
        None,
        {"tennis": EloRating()},
        {"tennis": GlickoRating()},
        now=now,
    )
    assert any(str(row.get("event_uid")) == "today-match" for row in preds)
    repo.save_predictions(preds)

    result_path = tmp_path / "today.csv"
    result_path.write_text(
        "Date,Winner,Loser,Score,Tournament\n"
        f"{event.start_at.date().isoformat()},Djokovic N.,Alcaraz C.,6-4 6-4,ATP\n",
        encoding="utf-8",
    )
    report = ingest_tennis_results_report(result_path, repo)
    assert report.stored == 1

    settle = backfill_prediction_outcomes(repo)
    assert settle["settled"] >= 1
    outcomes = [row for row in prediction_outcomes(repo) if row["event_uid"] == "today-match"]
    assert outcomes
    winner = next(row for row in outcomes if row["outcome"] == "p2")
    assert winner["actual"] == 1
