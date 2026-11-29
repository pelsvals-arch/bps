from datetime import datetime, timedelta, timezone

from betdash.config import Settings
from betdash.db.repository import Repository, Snapshot, init_db
from betdash.models.baseline import EloRating, GlickoRating
from betdash.models.trainer import Trainer
from betdash.normalize.models import CanonicalEvent

DIST = {((6, 4), (6, 3)): 1.0}


def test_generate_predictions_passes_blend_distribution(tmp_path, monkeypatch):
    repo = Repository(str(tmp_path / "feed.db"))
    init_db(repo.path)
    repo.upsert_canonical_event(
        CanonicalEvent(
            event_uid="feed-match",
            sport="tennis",
            league="ATP",
            participant_ids=("p1", "p2"),
            start_at=datetime.now(timezone.utc) + timedelta(hours=1),
            mapping_confidence=1.0,
        )
    )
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
        trainer,
        "_score_distribution_rows",
        lambda *args, **kwargs: [blend_row],
    )
    seen = {}
    original = trainer._market_probs

    def capture(*args, **kwargs):
        seen.update(kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(trainer, "_market_probs", capture)
    trainer._generate_predictions("run", None, {"tennis": EloRating()}, {"tennis": GlickoRating()})
    assert seen.get("score_distribution") == DIST


def test_generate_predictions_filters_winner_snaps_for_prior(tmp_path, monkeypatch):
    repo = Repository(str(tmp_path / "feed.db"))
    init_db(repo.path)
    start_at = datetime.now(timezone.utc) + timedelta(hours=1)
    observed_at = datetime.now(timezone.utc)
    repo.upsert_canonical_event(
        CanonicalEvent(
            event_uid="feed-match",
            sport="tennis",
            league="ATP",
            participant_ids=("p1", "p2"),
            start_at=start_at,
            mapping_confidence=1.0,
        )
    )
    snaps = [
        Snapshot("feed-match", "a", "match_winner", "p1", 2.0, observed_at, "a-p1", "1"),
        Snapshot("feed-match", "a", "match_winner", "p2", 2.0, observed_at, "a-p2", "1"),
        Snapshot("feed-match", "b", "match_winner", "p1", 1.8, observed_at, "b-p1", "1"),
        Snapshot("feed-match", "b", "match_winner", "p2", 2.2, observed_at, "b-p2", "1"),
        Snapshot(
            "feed-match", "a", "total_games", "over", 1.9, observed_at, "a-over", "1", line=2.5
        ),
        Snapshot(
            "feed-match", "a", "total_games", "under", 1.9, observed_at, "a-under", "1", line=2.5
        ),
    ]
    monkeypatch.setattr(repo, "last_snapshots", lambda event_uid: snaps)
    trainer = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    monkeypatch.setattr(trainer, "_score_distribution_rows", lambda *args, **kwargs: [])
    seen = {}

    def capture(passed_snaps, *args, **kwargs):
        seen["snaps"] = passed_snaps
        return 0.5, 2

    monkeypatch.setattr(trainer, "_market_p1_from_snapshots", capture)
    trainer._generate_predictions("run", None, {"tennis": EloRating()}, {"tennis": GlickoRating()})

    assert seen["snaps"]
    assert all(str(s.market) == "match_winner" for s in seen["snaps"])


def test_generate_predictions_skips_handicap_without_line(tmp_path, monkeypatch):
    repo = Repository(str(tmp_path / "feed.db"))
    init_db(repo.path)
    start_at = datetime.now(timezone.utc) + timedelta(hours=1)
    observed_at = datetime.now(timezone.utc)
    repo.upsert_canonical_event(
        CanonicalEvent(
            event_uid="feed-match",
            sport="tennis",
            league="ATP",
            participant_ids=("p1", "p2"),
            start_at=start_at,
            mapping_confidence=1.0,
        )
    )
    snaps = [
        Snapshot("feed-match", "a", "match_winner", "p1", 2.0, observed_at, "a-p1", "1"),
        Snapshot("feed-match", "a", "match_winner", "p2", 2.0, observed_at, "a-p2", "1"),
        Snapshot(
            "feed-match", "a", "game_handicap", "p1", 2.0, observed_at, "a-hcp", "1", line=None
        ),
    ]
    monkeypatch.setattr(repo, "last_snapshots", lambda event_uid: snaps)
    trainer = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    monkeypatch.setattr(trainer, "_score_distribution_rows", lambda *args, **kwargs: [])

    preds = trainer._generate_predictions(
        "run", None, {"tennis": EloRating()}, {"tennis": GlickoRating()}
    )

    assert not any(str(p["market"]) == "game_handicap" for p in preds)
    assert any(str(p["market"]) == "match_winner" for p in preds)


def test_generate_predictions_keeps_totals_with_line(tmp_path, monkeypatch):
    repo = Repository(str(tmp_path / "feed.db"))
    init_db(repo.path)
    start_at = datetime.now(timezone.utc) + timedelta(hours=1)
    observed_at = datetime.now(timezone.utc)
    repo.upsert_canonical_event(
        CanonicalEvent(
            event_uid="feed-match",
            sport="tennis",
            league="ATP",
            participant_ids=("p1", "p2"),
            start_at=start_at,
            mapping_confidence=1.0,
        )
    )
    snaps = [
        Snapshot(
            "feed-match", "a", "total_games", "over", 1.9, observed_at, "a-over", "1", line=2.5
        ),
        Snapshot(
            "feed-match", "a", "total_games", "under", 1.9, observed_at, "a-under", "1", line=2.5
        ),
        Snapshot(
            "feed-match", "b", "total_games", "over", 2.0, observed_at, "b-over", "1", line=2.5
        ),
        Snapshot(
            "feed-match", "b", "total_games", "under", 1.8, observed_at, "b-under", "1", line=2.5
        ),
    ]
    monkeypatch.setattr(repo, "last_snapshots", lambda event_uid: snaps)
    trainer = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    monkeypatch.setattr(trainer, "_score_distribution_rows", lambda *args, **kwargs: [])

    preds = trainer._generate_predictions(
        "run", None, {"tennis": EloRating()}, {"tennis": GlickoRating()}
    )

    totals = [p for p in preds if str(p["market"]) == "total_games"]
    assert totals
    assert all(float(p["line"]) == 2.5 for p in totals)
