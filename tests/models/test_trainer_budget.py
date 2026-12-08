from datetime import datetime, timedelta, timezone

from tests.models.test_trainer import _add_future_event, _seed_repo

from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.models.trainer import Trainer


def _trainer(tmp_path, **settings_overrides) -> Trainer:
    return Trainer(
        Repository(str(tmp_path / "b.sqlite")),
        Settings(checkpoint_dir=str(tmp_path / "ckpt"), **settings_overrides),
    )


def test_budget_zero_defers_uncached_events(tmp_path, monkeypatch):
    repo = _seed_repo(tmp_path)
    _add_future_event(repo, "f1")
    t = Trainer(
        repo,
        Settings(checkpoint_dir=str(tmp_path / "ckpt"), prediction_refresh_budget_seconds=0.0),
    )
    t._state["last_run_id"] = "base"
    calls = []
    monkeypatch.setattr(t, "_score_distribution_rows", lambda *a, **k: calls.append(1) or [])
    monkeypatch.setattr("betdash.models.trainer.compare_backends_by_simulation", lambda *a, **k: {})
    t.step()
    assert calls == []
    assert t._state["pending_prediction_uids"] == ["f1"]


def test_pending_survives_restart(tmp_path, monkeypatch):
    repo = _seed_repo(tmp_path)
    _add_future_event(repo, "f1")
    t = Trainer(
        repo,
        Settings(checkpoint_dir=str(tmp_path / "ckpt"), prediction_refresh_budget_seconds=0.0),
    )
    t._state["last_run_id"] = "base"
    monkeypatch.setattr("betdash.models.trainer.compare_backends_by_simulation", lambda *a, **k: {})
    t.step()
    t2 = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")))
    assert t2._state["pending_prediction_uids"] == ["f1"]


def test_keep_prediction_rows_keeps_deferred_future_event(tmp_path):
    t = _trainer(tmp_path)
    now = datetime.now(timezone.utc)
    existing = [
        {
            "prediction_id": "a",
            "event_uid": "deferred",
            "event_start_at": (now + timedelta(hours=3)).isoformat(),
        },
        {
            "prediction_id": "b",
            "event_uid": "started",
            "event_start_at": (now - timedelta(minutes=1)).isoformat(),
        },
        {
            "prediction_id": "c",
            "event_uid": "regenerated",
            "event_start_at": (now + timedelta(hours=2)).isoformat(),
        },
    ]
    keep = t._keep_prediction_rows(
        existing,
        changed_uids={"deferred", "regenerated"},
        pending_uids={"deferred"},
        resolved_uids=set(),
        event_starts={
            "deferred": now + timedelta(hours=3),
            "regenerated": now + timedelta(hours=2),
        },
        now=now,
    )
    assert [row["prediction_id"] for row in keep] == ["a"]


def test_pending_queue_capped(tmp_path):
    t = _trainer(tmp_path)
    t._state["pending_prediction_uids"] = [f"e{i}" for i in range(1500)]
    t._cap_pending_prediction_uids()
    assert len(t._state["pending_prediction_uids"]) == 1000
    assert t._state["pending_prediction_uids"][-1] == "e999"
