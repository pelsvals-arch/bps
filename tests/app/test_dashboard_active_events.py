from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from betdash.app.dashboard import StreamlitRuntime


def _event(uid, start_at):
    return SimpleNamespace(
        event_uid=uid,
        sport="tennis",
        league="L",
        start_at=start_at,
    )


def test_model_predictions_excludes_finished_and_stale_matches():
    now = datetime.now(timezone.utc)
    events = [
        _event("stale", now - timedelta(hours=24)),
        _event("live", now - timedelta(hours=1)),
        _event("future", now + timedelta(hours=1)),
        _event("unknown", None),
    ]
    rows = [
        {
            "event_uid": e.event_uid,
            "market": "match_winner",
            "outcome": "p1",
            "model_prob": 0.6,
        }
        for e in events
    ]
    rt = object.__new__(StreamlitRuntime)
    rt.repository = SimpleNamespace(
        predictions=lambda limit: rows,
        events_for_resolution=lambda: events,
    )
    rt._event_labels = lambda evs: {}

    out = rt.model_predictions(limit=10)

    assert {row["event_uid"] for row in out} == {"live", "future", "unknown"}


def _seed_event_with_odds(repo, uid, start_at, observed_at):
    from betdash.db.repository import Snapshot

    repo.upsert_canonical_event(
        SimpleNamespace(
            event_uid=uid,
            sport="tennis",
            league="L",
            participant_ids=("a", "b"),
            start_at=start_at,
            mapping_confidence=1.0,
        ),
        market_close_at=None,
    )
    repo.save_snapshots(
        [
            Snapshot(
                uid,
                bk,
                "match_winner",
                outcome,
                odds,
                observed_at,
                "s",
                "v1",
                False,
                None,
                None,
                None,
            )
            for bk in ("b1", "b2")
            for outcome, odds in (("p1", 2.0), ("p2", 1.8))
        ]
    )


def test_opportunity_feed_excludes_stale_matches(tmp_path):
    from betdash.config import Settings
    from betdash.db.repository import Repository

    now = datetime.now(timezone.utc)
    repo = Repository(str(tmp_path / "feed.sqlite"))
    _seed_event_with_odds(repo, "stale", now - timedelta(hours=24), now - timedelta(hours=24))
    _seed_event_with_odds(repo, "future", now + timedelta(hours=1), now - timedelta(minutes=5))

    feed = StreamlitRuntime(
        settings=Settings(db_path=str(tmp_path / "feed.sqlite"))
    ).opportunity_feed()

    assert {row["event_uid"] for row in feed} == {"future"}


def test_market_depth_excludes_stale_matches(tmp_path):
    from betdash.config import Settings
    from betdash.db.repository import Repository

    now = datetime.now(timezone.utc)
    repo = Repository(str(tmp_path / "depth.sqlite"))
    _seed_event_with_odds(repo, "stale", now - timedelta(hours=24), now - timedelta(hours=24))
    _seed_event_with_odds(repo, "future", now + timedelta(hours=1), now - timedelta(minutes=5))

    rows = StreamlitRuntime(
        settings=Settings(db_path=str(tmp_path / "depth.sqlite"))
    ).market_depth()

    assert {row["event_uid"] for row in rows} == {"future"}
