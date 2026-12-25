import json

from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.models.model_artifact import MAINTENANCE_REPORT_FILENAME, artifact_path
from betdash.models.trainer import Trainer


def _trainer(tmp_path) -> Trainer:
    return Trainer(
        Repository(str(tmp_path / "b.sqlite")),
        Settings(checkpoint_dir=str(tmp_path / "ckpt")),
    )


def test_run_maintenance_writes_artifact_and_report_without_db_writes(tmp_path, monkeypatch):
    t = _trainer(tmp_path)
    t._state["processed_rows"] = [{"event_uid": "e", "observed_at": "2026-01-01", "actual": 1}]
    monkeypatch.setattr(t, "_walk_forward_oof_rows", lambda rows: [])
    monkeypatch.setattr(t, "_walk_forward_summary_from_oof_rows", lambda rows: {"accuracy": 0.5})
    monkeypatch.setattr(
        t, "_fit_model", lambda rows, **k: {"type": "stub", "model": None, "features": []}
    )
    monkeypatch.setattr(t, "_build_metrics", lambda *a, **k: {"accuracy": 0.5})
    monkeypatch.setattr(
        t.repo,
        "replace_predictions",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("db write")),
    )
    report = t.run_maintenance()
    assert report["artifact_written"] is True
    assert artifact_path(tmp_path / "ckpt").exists()
    saved = json.loads(
        (tmp_path / "ckpt" / MAINTENANCE_REPORT_FILENAME).read_text(encoding="utf-8")
    )
    assert saved["metrics"] == {"accuracy": 0.5}


def test_run_maintenance_saves_artifact_even_when_checkpoint_changed(tmp_path, monkeypatch):
    t = _trainer(tmp_path)
    t._state["processed_rows"] = [{"event_uid": "e", "observed_at": "2026-01-01", "actual": 1}]
    t._state["model_backend"] = "logreg"
    t._atomic_write_checkpoint()
    monkeypatch.setattr(t, "_walk_forward_oof_rows", lambda rows: [])
    monkeypatch.setattr(t, "_walk_forward_summary_from_oof_rows", lambda rows: {})
    monkeypatch.setattr(t, "_build_metrics", lambda *a, **k: {})

    def _fit_and_change(rows, **kwargs):
        # Simulate worker advancing checkpoint while maintenance is running.
        t._state["processed_rows"].append(
            {"event_uid": "e2", "observed_at": "2026-01-02", "actual": 0}
        )
        t._atomic_write_checkpoint()
        return {"type": "stub", "model": None, "features": []}

    monkeypatch.setattr(t, "_fit_model", _fit_and_change)
    report = t.run_maintenance()
    # Artifact is for the rows maintenance actually trained on (digest-bound).
    assert report["artifact_written"] is True
    assert report["artifact_status"] == "written_or_up_to_date"
    assert report["backend_type"] == "logreg"
    assert artifact_path(tmp_path / "ckpt").exists()


def test_run_maintenance_writes_report_when_artifact_save_fails(tmp_path, monkeypatch):
    t = _trainer(tmp_path)
    t._state["processed_rows"] = [{"event_uid": "e", "observed_at": "2026-01-01", "actual": 1}]
    t._state["model_backend"] = "logreg"
    monkeypatch.setattr(t, "_walk_forward_oof_rows", lambda rows: [])
    monkeypatch.setattr(t, "_walk_forward_summary_from_oof_rows", lambda rows: {})
    monkeypatch.setattr(t, "_build_metrics", lambda *a, **k: {})
    monkeypatch.setattr(
        t, "_fit_model", lambda rows, **k: {"type": "stub", "model": None, "features": []}
    )
    monkeypatch.setattr(
        "betdash.models.trainer.save_model_artifact",
        lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")),
    )
    report = t.run_maintenance()
    assert report["artifact_written"] is False
    assert report["artifact_status"] == "save_failed_or_conflict"
    assert report["backend_type"] == "logreg"
    saved = json.loads(
        (tmp_path / "ckpt" / MAINTENANCE_REPORT_FILENAME).read_text(encoding="utf-8")
    )
    assert saved["artifact_written"] is False
    assert saved["artifact_status"] == "save_failed_or_conflict"


def test_run_maintenance_includes_settled_clv_summary(tmp_path, monkeypatch):
    t = _trainer(tmp_path)
    t._state["processed_rows"] = [{"event_uid": "e", "observed_at": "2026-01-01", "actual": 1}]
    monkeypatch.setattr(t, "_walk_forward_oof_rows", lambda rows: [])
    monkeypatch.setattr(t, "_walk_forward_summary_from_oof_rows", lambda rows: {})
    monkeypatch.setattr(
        t, "_fit_model", lambda rows, **k: {"type": "stub", "model": None, "features": []}
    )
    monkeypatch.setattr(t, "_build_metrics", lambda *a, **k: {})
    with t.repo.connection() as conn:
        conn.execute(
            """
            INSERT INTO prediction_outcomes(
                prediction_id, event_uid, market, outcome, model_prob, odds_decimal, actual, brier, log_loss, clv, settled_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                "p1",
                "e1",
                "match_winner",
                "p1",
                0.6,
                2.0,
                1,
                0.16,
                0.51,
                0.02,
                "2026-01-02T00:00:00+00:00",
            ),
        )
        conn.commit()
    report = t.run_maintenance()
    assert report["settled_clv"]["match_winner"]["n"] == 1
    assert report["settled_clv"]["match_winner"]["avg_clv"] == 0.02
    assert "betting_training" in report
    assert report["betting_training"]["gate"] == "NO_GO"


def test_run_maintenance_records_oof_errors(tmp_path, monkeypatch):
    t = _trainer(tmp_path)
    t._state["processed_rows"] = [{"event_uid": "e", "observed_at": "2026-01-01", "actual": 1}]
    monkeypatch.setattr(
        t,
        "_walk_forward_oof_rows",
        lambda rows: (_ for _ in ()).throw(RuntimeError("oof boom")),
    )
    monkeypatch.setattr(t, "_walk_forward_summary_from_oof_rows", lambda rows: {})
    monkeypatch.setattr(
        t, "_fit_model", lambda rows, **k: {"type": "stub", "model": None, "features": []}
    )
    monkeypatch.setattr(t, "_build_metrics", lambda *a, **k: {})
    report = t.run_maintenance()
    assert any("oof boom" in error for error in report["errors"])


def test_run_maintenance_records_fit_errors(tmp_path, monkeypatch):
    t = _trainer(tmp_path)
    t._state["processed_rows"] = [{"event_uid": "e", "observed_at": "2026-01-01", "actual": 1}]
    monkeypatch.setattr(t, "_walk_forward_oof_rows", lambda rows: [])
    monkeypatch.setattr(t, "_walk_forward_summary_from_oof_rows", lambda rows: {})
    monkeypatch.setattr(
        t,
        "_fit_model",
        lambda rows, **k: (_ for _ in ()).throw(RuntimeError("fit boom")),
    )
    report = t.run_maintenance()
    assert any("fit boom" in error for error in report["errors"])
    assert report["artifact_written"] is False


def test_run_maintenance_reports_unreadable_checkpoint(tmp_path, monkeypatch):
    t = _trainer(tmp_path)
    t._state["processed_rows"] = [{"event_uid": "e", "observed_at": "2026-01-01", "actual": 1}]
    monkeypatch.setattr(t, "_walk_forward_oof_rows", lambda rows: [])
    monkeypatch.setattr(t, "_walk_forward_summary_from_oof_rows", lambda rows: {})
    monkeypatch.setattr(t, "_build_metrics", lambda *a, **k: {})
    monkeypatch.setattr(
        t, "_fit_model", lambda rows, **k: {"type": "stub", "model": None, "features": []}
    )
    checkpoint = tmp_path / "ckpt" / "trainer_checkpoint.json"
    checkpoint.parent.mkdir(parents=True, exist_ok=True)
    checkpoint.write_text("not json", encoding="utf-8")
    report = t.run_maintenance()
    assert report["artifact_written"] is False
    assert report["artifact_status"] == "checkpoint_unreadable"
    assert report["errors"]
