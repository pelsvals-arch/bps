from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from betdash.app.dashboard import StreamlitRuntime
from betdash.config import Settings
from betdash.db.repository import Repository, Snapshot
from betdash.results.ingest import ResultRow


def _seed(tmp_path, *, finished: bool = False) -> Repository:
    db = tmp_path / "db.sqlite"
    repo = Repository(str(db))
    for uid in ("e1", "e2"):
        repo.upsert_canonical_event(
            SimpleNamespace(
                event_uid=uid,
                sport="tennis",
                league="L",
                participant_ids=("a", "b"),
                start_at=datetime.now(timezone.utc) + timedelta(hours=1),
                mapping_confidence=1.0,
            ),
            market_close_at=None,
        )
        repo.save_snapshots(
            [
                Snapshot(
                    uid,
                    "b1",
                    "match_winner",
                    "p1",
                    2.0,
                    datetime(2026, 1, 1, tzinfo=timezone.utc),
                    "s",
                    "v1",
                    False,
                    None,
                    None,
                )
            ]
        )
    if finished:
        repo.save_result(
            "e1",
            ResultRow(
                participant_a="a",
                participant_b="b",
                date="2026-01-02",
                score="2:0",
                league="L",
            ),
        )
        assert any(e.event_uid == "e1" for e in repo.events_for_resolution())
    return repo


def test_opportunity_feed_skips_finished_events(tmp_path):
    _seed(tmp_path, finished=True)
    rt = StreamlitRuntime(settings=Settings(db_path=str(tmp_path / "db.sqlite")))
    uids = {row["event_uid"] for row in rt.opportunity_feed()}
    assert "e1" not in uids
    assert "e2" in uids


def test_market_depth_skips_finished_events(tmp_path):
    _seed(tmp_path, finished=True)
    rt = StreamlitRuntime(settings=Settings(db_path=str(tmp_path / "db.sqlite")))
    uids = {row["event_uid"] for row in rt.market_depth()}
    assert "e1" not in uids
    assert "e2" in uids


def test_finished_event_uids_without_results_attribute():
    rt = object.__new__(StreamlitRuntime)
    assert rt._finished_event_uids(object()) == set()


def test_opportunity_feed_skips_linked_finished_events(tmp_path):
    repo = _seed(tmp_path, finished=False)
    with repo.connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO prediction_result_links "
            "(prediction_event_uid, result_event_uid, confidence) VALUES (?,?,?)",
            ("e1", "espn:1", 1.0),
        )
    rt = StreamlitRuntime(settings=Settings(db_path=str(tmp_path / "db.sqlite")))
    uids = {row["event_uid"] for row in rt.opportunity_feed()}
    assert "e1" not in uids
    assert "e2" in uids


class _BrokenRepo:
    def results(self):
        raise RuntimeError("db down")


def test_finished_event_uids_returns_empty_on_error():
    rt = object.__new__(StreamlitRuntime)
    assert rt._finished_event_uids(_BrokenRepo()) == set()


class _BrokenLinksRepo:
    def results(self):
        return []

    def linked_prediction_event_uids(self):
        raise RuntimeError("links down")


def test_finished_event_uids_ignores_broken_links():
    rt = object.__new__(StreamlitRuntime)
    assert rt._finished_event_uids(_BrokenLinksRepo()) == set()


def test_model_predictions_skips_finished_rows(tmp_path, monkeypatch):
    _seed(tmp_path, finished=True)
    rt = StreamlitRuntime(settings=Settings(db_path=str(tmp_path / "db.sqlite")))
    monkeypatch.setattr(Repository, "predictions", lambda self, limit=200: [{"event_uid": "e1"}])
    assert rt.model_predictions() == []
