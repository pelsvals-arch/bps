from datetime import datetime, timedelta, timezone

from tests.models.test_trainer import _add_future_event, _seed_repo

from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.models import trainer as trainer_module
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
    assert [row["prediction_id"] for row in keep] == ["a", "b"]


def test_pending_queue_capped(tmp_path):
    t = _trainer(tmp_path)
    t._state["pending_prediction_uids"] = [f"e{i}" for i in range(1500)]
    t._cap_pending_prediction_uids()
    assert len(t._state["pending_prediction_uids"]) == 1000
    assert t._state["pending_prediction_uids"][-1] == "e999"


def test_deferred_events_keep_stored_predictions(tmp_path, monkeypatch):
    repo = _seed_repo(tmp_path)
    _add_future_event(repo, "f1")
    checkpoint = tmp_path / "ckpt"
    monkeypatch.setattr("betdash.models.trainer.compare_backends_by_simulation", lambda *a, **k: {})
    first = Trainer(
        repo,
        Settings(checkpoint_dir=str(checkpoint), prediction_refresh_budget_seconds=10_000.0),
    )
    first.step()
    run_id = first._state["last_run_id"]
    assert any(row["event_uid"] == "f1" for row in repo.predictions_for_run(run_id))
    second = Trainer(
        repo,
        Settings(checkpoint_dir=str(checkpoint), prediction_refresh_budget_seconds=0.0),
    )
    second._state["last_snapshot_id"] = 1
    second.step()
    assert any(row["event_uid"] == "f1" for row in repo.predictions_for_run(run_id))
    assert "f1" in second._state["pending_prediction_uids"]


def test_budget_exhaustion_stops_feature_work_for_remaining_events(tmp_path, monkeypatch):
    repo = _seed_repo(tmp_path)
    for uid in ("f1", "f2", "f3"):
        _add_future_event(repo, uid)
    t = Trainer(
        repo,
        Settings(checkpoint_dir=str(tmp_path / "ckpt"), prediction_refresh_budget_seconds=0.0),
    )
    t._state["last_run_id"] = "base"
    monkeypatch.setattr(t, "_collect_new_rows", lambda *a, **k: [])
    monkeypatch.setattr("betdash.models.trainer.compare_backends_by_simulation", lambda *a, **k: {})
    monkeypatch.setattr(t, "_score_distribution_rows", lambda *a, **k: [])
    feature_calls = []
    original = trainer_module.build_features

    def counting(event, *args, **kwargs):
        feature_calls.append(event.event_uid)
        return original(event, *args, **kwargs)

    monkeypatch.setattr(trainer_module, "build_features", counting)
    t.step()
    assert feature_calls == ["f1"]
    assert set(t._state["pending_prediction_uids"]) == {"f1", "f2", "f3"}


def test_pending_state_capped_but_rows_survive(tmp_path, monkeypatch):
    repo = _seed_repo(tmp_path)
    for uid in ("f1", "f2", "f3"):
        _add_future_event(repo, uid)
    checkpoint = tmp_path / "ckpt"
    monkeypatch.setattr("betdash.models.trainer.compare_backends_by_simulation", lambda *a, **k: {})
    first = Trainer(
        repo,
        Settings(checkpoint_dir=str(checkpoint), prediction_refresh_budget_seconds=10_000.0),
    )
    first.step()
    run_id = first._state["last_run_id"]
    monkeypatch.setattr("betdash.models.trainer.MAX_PENDING_PREDICTION_UIDS", 2)
    second = Trainer(
        repo,
        Settings(checkpoint_dir=str(checkpoint), prediction_refresh_budget_seconds=0.0),
    )
    second._state["last_snapshot_id"] = 1
    second.step()
    assert len(second._state["pending_prediction_uids"]) == 2
    kept_uids = {row["event_uid"] for row in repo.predictions_for_run(run_id)}
    assert {"f1", "f2", "f3"} <= kept_uids


def test_prediction_row_key_falls_back_without_id(tmp_path):
    t = _trainer(tmp_path)
    row = {"event_uid": "e1", "market": "match_winner", "outcome": "p1", "line": None}
    assert t._prediction_row_key(row) == "e1|match_winner|p1|"


def test_keep_prediction_rows_drops_resolved_and_keeps_started(tmp_path):
    t = _trainer(tmp_path)
    now = datetime.now(timezone.utc)
    existing = [
        {
            "prediction_id": "a",
            "event_uid": "resolved",
            "event_start_at": (now + timedelta(hours=3)).isoformat(),
        },
        {
            "prediction_id": "b",
            "event_uid": "started",
            "event_start_at": (now - timedelta(minutes=1)).isoformat(),
        },
        {
            "prediction_id": "c",
            "event_uid": "future",
            "event_start_at": (now + timedelta(hours=2)).isoformat(),
        },
    ]
    keep = t._keep_prediction_rows(
        existing,
        changed_uids=set(),
        pending_uids=set(),
        resolved_uids={"resolved"},
        event_starts={
            "resolved": now + timedelta(hours=3),
            "started": now - timedelta(minutes=1),
            "future": now + timedelta(hours=2),
        },
        now=now,
    )
    assert [row["prediction_id"] for row in keep] == ["b", "c"]


def test_keep_prediction_rows_retires_started_rows_past_retention(tmp_path):
    t = _trainer(tmp_path, prediction_keep_days=30)
    now = datetime.now(timezone.utc)
    existing = [
        {
            "prediction_id": "old",
            "event_uid": "old",
            "event_start_at": (now - timedelta(days=40)).isoformat(),
        },
        {
            "prediction_id": "recent",
            "event_uid": "recent",
            "event_start_at": (now - timedelta(days=2)).isoformat(),
        },
        {
            "prediction_id": "future",
            "event_uid": "future",
            "event_start_at": (now + timedelta(hours=2)).isoformat(),
        },
    ]
    keep = t._keep_prediction_rows(
        existing,
        changed_uids=set(),
        pending_uids=set(),
        resolved_uids=set(),
        event_starts={
            "old": now - timedelta(days=40),
            "recent": now - timedelta(days=2),
            "future": now + timedelta(hours=2),
        },
        now=now,
    )
    assert [row["prediction_id"] for row in keep] == ["recent", "future"]


def test_started_event_keeps_predictions_until_resolved(tmp_path, monkeypatch):
    repo = _seed_repo(tmp_path)
    _add_future_event(repo, "f1")
    checkpoint = tmp_path / "ckpt"
    monkeypatch.setattr("betdash.models.trainer.compare_backends_by_simulation", lambda *a, **k: {})
    first = Trainer(
        repo,
        Settings(checkpoint_dir=str(checkpoint), prediction_refresh_budget_seconds=10_000.0),
    )
    first.step()
    run_id = first._state["last_run_id"]
    assert any(row["event_uid"] == "f1" for row in repo.predictions_for_run(run_id))
    with repo.connection() as conn:
        conn.execute(
            "UPDATE canonical_events SET start_at = ? WHERE event_uid = ?",
            ((datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(), "f1"),
        )
    second = Trainer(
        repo,
        Settings(checkpoint_dir=str(checkpoint), prediction_refresh_budget_seconds=0.0),
    )
    second._state["last_snapshot_id"] = 1
    second.step()
    assert any(row["event_uid"] == "f1" for row in repo.predictions_for_run(run_id))


def test_resolved_link_drops_started_predictions(tmp_path, monkeypatch):
    repo = _seed_repo(tmp_path)
    _add_future_event(repo, "f1")
    checkpoint = tmp_path / "ckpt"
    monkeypatch.setattr("betdash.models.trainer.compare_backends_by_simulation", lambda *a, **k: {})
    first = Trainer(
        repo,
        Settings(checkpoint_dir=str(checkpoint), prediction_refresh_budget_seconds=10_000.0),
    )
    first.step()
    run_id = first._state["last_run_id"]
    with repo.connection() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO prediction_result_links "
            "(prediction_event_uid, result_event_uid, confidence) VALUES (?,?,?)",
            ("f1", "espn:1", 1.0),
        )
    second = Trainer(
        repo,
        Settings(checkpoint_dir=str(checkpoint), prediction_refresh_budget_seconds=0.0),
    )
    second._state["last_snapshot_id"] = 1
    second.step()
    assert not any(row["event_uid"] == "f1" for row in repo.predictions_for_run(run_id))


def test_merge_deferred_rows_skips_regenerated_and_keeps_started(tmp_path):
    t = _trainer(tmp_path)
    now = datetime.now(timezone.utc)
    existing = [
        {
            "prediction_id": "a",
            "event_uid": "regenerated",
            "event_start_at": (now + timedelta(hours=3)).isoformat(),
        },
        {
            "prediction_id": "b",
            "event_uid": "past",
            "event_start_at": (now - timedelta(minutes=1)).isoformat(),
        },
        {
            "prediction_id": "c",
            "event_uid": "deferred",
            "event_start_at": (now + timedelta(hours=2)).isoformat(),
        },
    ]
    keep = [
        {
            "prediction_id": "k",
            "event_uid": "regenerated",
            "event_start_at": (now + timedelta(hours=3)).isoformat(),
        },
        {
            "prediction_id": "m",
            "event_uid": "deferred",
            "event_start_at": (now + timedelta(hours=2)).isoformat(),
        },
    ]
    preds = [
        {
            "prediction_id": "p",
            "event_uid": "regenerated",
            "event_start_at": (now + timedelta(hours=3)).isoformat(),
        }
    ]
    t._pending_after_generation = ["regenerated", "past", "deferred"]
    merged = t._merge_deferred_rows(existing, keep, preds, now=now)
    ids = [row["prediction_id"] for row in merged]
    assert "a" not in ids
    assert "b" in ids
    assert "c" in ids
    assert "m" in ids
    assert "k" not in ids
    assert ids[-1] == "p"


def test_merge_deferred_rows_skips_undatable_and_retired_rows(tmp_path):
    t = _trainer(tmp_path, prediction_keep_days=30)
    now = datetime.now(timezone.utc)
    existing = [
        {"prediction_id": "none", "event_uid": "none", "event_start_at": None},
        {
            "prediction_id": "old",
            "event_uid": "old",
            "event_start_at": (now - timedelta(days=60)).isoformat(),
        },
    ]
    t._pending_after_generation = ["old"]
    merged = t._merge_deferred_rows(
        existing, [], [{"prediction_id": "p", "event_uid": "x"}], now=now
    )
    assert [row["prediction_id"] for row in merged] == ["p"]


def test_cap_pending_handles_non_list_state(tmp_path):
    t = _trainer(tmp_path)
    t._state["pending_prediction_uids"] = "not-a-list"
    t._cap_pending_prediction_uids()
    assert t._state["pending_prediction_uids"] == []
