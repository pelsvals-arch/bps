from datetime import datetime, timezone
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
                start_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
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


class _BrokenRepo:
    def results(self):
        raise RuntimeError("db down")


def test_finished_event_uids_returns_empty_on_error():
    rt = object.__new__(StreamlitRuntime)
    assert rt._finished_event_uids(_BrokenRepo()) == set()


def test_model_predictions_skips_finished_rows(tmp_path, monkeypatch):
    _seed(tmp_path, finished=True)
    rt = StreamlitRuntime(settings=Settings(db_path=str(tmp_path / "db.sqlite")))
    monkeypatch.setattr(
        Repository, "predictions", lambda self, limit=200: [{"event_uid": "e1"}]
    )
    assert rt.model_predictions() == []
