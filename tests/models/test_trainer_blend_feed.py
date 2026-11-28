from datetime import datetime, timedelta, timezone

from betdash.config import Settings
from betdash.db.repository import Repository, init_db
from betdash.models.baseline import EloRating, GlickoRating
from betdash.models.trainer import Trainer
from betdash.normalize.models import CanonicalEvent

DIST = {((6, 4), (6, 3)): 1.0}


def test_generate_predictions_passes_blend_distribution(tmp_path, monkeypatch):
    repo = Repository(str(tmp_path / "feed.db"))
    init_db(repo.path)
    repo.upsert_canonical_event(CanonicalEvent(
        event_uid="feed-match", sport="tennis", league="ATP",
        participant_ids=("p1", "p2"),
        start_at=datetime.now(timezone.utc) + timedelta(hours=1),
        mapping_confidence=1.0,
    ))
    trainer = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    blend_row = {
        "event_uid": "feed-match",
        "model_run_id": "run",
        "provider": "blend",
        "observed_at": datetime.now(timezone.utc),
        "distribution": DIST,
        "p1_prob": 0.5,
        "blend_weight": 0.5,
    }
    monkeypatch.setattr(
        trainer, "_score_distribution_rows",
        lambda *args, **kwargs: [blend_row],
    )
    seen = {}
    original = trainer._market_probs

    def capture(*args, **kwargs):
        seen.update(kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(trainer, "_market_probs", capture)
    trainer._generate_predictions(
        "run", None, {"tennis": EloRating()}, {"tennis": GlickoRating()}
    )
    assert seen.get("score_distribution") == DIST
