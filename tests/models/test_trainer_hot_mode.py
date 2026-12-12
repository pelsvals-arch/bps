from datetime import datetime, timedelta, timezone

from tests.models.test_trainer import _add_future_event, _add_result_event, _seed_repo

from betdash.config import Settings
from betdash.db.repository import Repository
from betdash.models import trainer as trainer_module
from betdash.models.model_artifact import write_maintenance_report
from betdash.models.trainer import Trainer


def _trainer(tmp_path, **kwargs) -> Trainer:
    return Trainer(
        Repository(str(tmp_path / "b.sqlite")),
        Settings(checkpoint_dir=str(tmp_path / "ckpt")),
        **kwargs,
    )


def test_comparison_disabled_in_hot_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(
        Trainer, "_should_compare_backends", staticmethod(lambda runs, backend: True)
    )
    assert _trainer(tmp_path, heavy_work=False)._comparison_enabled() is False
    assert _trainer(tmp_path, heavy_work=True)._comparison_enabled() is True


def test_hot_step_skips_backend_comparison(tmp_path, monkeypatch):
    repo = _seed_repo(tmp_path)
    _add_future_event(repo, "f1")
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")), heavy_work=False)
    t._state["last_run_id"] = "base"
    calls = []
    monkeypatch.setattr(
        trainer_module, "compare_backends_by_simulation", lambda *a, **k: calls.append(1) or {}
    )
    monkeypatch.setattr(
        Trainer, "_should_compare_backends", staticmethod(lambda runs, backend: True)
    )
    t.step()
    assert calls == []


def test_predictions_stay_on_last_run_id(tmp_path):
    repo = _seed_repo(tmp_path)
    _add_future_event(repo, "f1")
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")), heavy_work=False)
    t.step()
    run_id = t._state["last_run_id"]
    assert repo.predictions_for_run(run_id)
    t.step()
    assert t._state["last_run_id"] == run_id
    assert repo.predictions_for_run(run_id)


def test_hot_step_skips_heavy_metrics(tmp_path, monkeypatch):
    repo = _seed_repo(tmp_path)
    _add_future_event(repo, "f1")
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")), heavy_work=False)
    t.step()
    _add_result_event(repo, uid="e2")

    calls: list[str] = []

    def _forbidden(name: str):
        def _raise(*args, **kwargs):
            calls.append(name)
            raise AssertionError(f"hot step must not run {name}")

        return _raise

    monkeypatch.setattr(Trainer, "_build_metrics", _forbidden("_build_metrics"))
    monkeypatch.setattr(Trainer, "_walk_forward_oof_rows", _forbidden("_walk_forward_oof_rows"))

    t.step()

    assert calls == []


def test_light_metrics_reuses_state_evaluation(tmp_path):
    t = _trainer(tmp_path, heavy_work=False)
    t._state["blend_alpha"] = 0.35
    t._state["calibration_breakpoints"] = [[0.0, 0.5, 1.0]]
    t._state["model_backend"] = "xgboost"

    metrics = t._light_metrics([{"event_uid": "a", "sport": "tennis"}], [{"event_uid": "b"}])

    assert metrics["samples"] == 1
    assert metrics["new_samples"] == 1
    assert metrics["sports"] == ["tennis"]
    assert metrics["model_type"] == "xgboost"
    assert metrics["blend_alpha"] == 0.35
    assert metrics["calibration_breakpoints"] == [[0.0, 0.5, 1.0]]
    # Observability keys are present but empty in light mode (no heavy eval).
    assert metrics["oof_brier"] is None
    assert metrics["oof_log_loss"] is None
    assert metrics["calibration_ece"] is None
    assert metrics["holdout"]["n"] == 0


def test_hot_first_run_without_rows_uses_light_metrics(tmp_path):
    t = _trainer(tmp_path, heavy_work=False)
    assert t._state.get("last_run_id") is None

    run = t.step()

    assert run.run_id
    assert t._state["last_run_id"] == run.run_id


def test_new_rows_reuse_prediction_run(tmp_path):
    repo = _seed_repo(tmp_path)
    _add_future_event(repo, "f1")
    t = Trainer(repo, Settings(checkpoint_dir=str(tmp_path / "ckpt")), heavy_work=False)
    t.step()
    first_run = t._state["last_run_id"]
    _add_result_event(repo, uid="e2")
    t.step()
    assert t._state["last_run_id"] == first_run
    with repo.connection() as conn:
        run_ids = {
            str(row[0]) for row in conn.execute("SELECT DISTINCT model_run_id FROM predictions")
        }
    assert run_ids == {first_run}


def test_backend_comparison_meta_marks_maintenance_source(tmp_path):
    t = _trainer(tmp_path)
    now = datetime.now(timezone.utc)
    write_maintenance_report(t.checkpoint_dir, {"created_at": now.isoformat()})
    tagged = t._tag_backend_comparison({"best": "logreg"}, now)
    assert tagged["_meta"]["source"] == "maintenance"
    assert tagged["_meta"]["stale"] is False


def test_backend_comparison_meta_marks_stale_report(tmp_path):
    t = _trainer(tmp_path)
    now = datetime.now(timezone.utc)
    write_maintenance_report(
        t.checkpoint_dir, {"created_at": (now - timedelta(days=8)).isoformat()}
    )
    tagged = t._tag_backend_comparison({"best": "logreg"}, now)
    assert tagged["_meta"]["stale"] is True


def test_backend_comparison_meta_is_stale_without_report(tmp_path):
    t = _trainer(tmp_path)
    tagged = t._tag_backend_comparison({"best": "logreg"}, datetime.now(timezone.utc))
    assert tagged["_meta"] == {"source": "worker", "generated_at": None, "stale": True}
